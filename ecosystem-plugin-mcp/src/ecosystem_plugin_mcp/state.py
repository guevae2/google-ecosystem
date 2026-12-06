"""Atomic state stores, CAS mutation approvals, 3-strike dispatch ledger, and process leases."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from typing import Any
from urllib.parse import urlparse

VALID_POLL_INTERVALS = frozenset({"1m", "5m", "15m", "manual"})
VALID_PROJECT_MODES = frozenset({"review", "auto_branch"})
VALID_HELPER_MODES = frozenset({"off", "triage_preview"})
VALID_HELPER_PROVIDERS = frozenset({"openai_compatible", "cloud_fast_tier"})
VALID_MEMORY_ROUTER_MODES = frozenset({"off", "embedding_only", "decision_and_embedding"})
VALID_EMBEDDING_PROVIDERS = frozenset({"gemini", "openai_compatible"})
VALID_UI_TABS = frozenset({"projects", "inbox", "research", "builds", "settings"})

ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

BACKOFF_SECONDS_BY_STRIKE: dict[int, int] = {
    1: 60,
    2: 300,
    3: 900,
}
QUARANTINE_STRIKES = 3
MAX_PENDING_APPROVALS = 128


class StateConflictError(ValueError):
    """Raised when a CAS revision/hash check fails or an approval token is invalid."""


class StateValidationError(ValueError):
    """Raised when configuration or state inputs violate safety/schema constraints."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def utc_iso_now() -> str:
    return utc_now().isoformat()


def resolve_state_dir(explicit: str | Path | None = None) -> Path:
    """Resolve canonical shared state root (`~/.config/google-ecosystem/state`)."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("ECOSYSTEM_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".config" / "google-ecosystem" / "state").resolve()


def resolve_plugin_data_dir(explicit: str | Path | None = None) -> Path:
    """Resolve plugin-private UI data directory (`${PLUGIN_DATA}` or fallback)."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("ECOSYSTEM_PLUGIN_DATA", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".config" / "google-ecosystem" / "plugin-data").resolve()


def file_sha256(path: str | Path) -> str:
    """Return hex SHA-256 of a file, or `'missing'` if absent."""
    p = Path(path)
    if not p.is_file():
        return "missing"
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(path: str | Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON with POSIX 0600 permissions and temp cleanup on error."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        if os.name == "posix":
            os.chmod(target, 0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def append_audit_jsonl(state_dir: Path, record: dict[str, Any]) -> None:
    """Append one compact JSONL line to `audit.jsonl` with POSIX 0600 permissions."""
    audit_path = state_dir / "audit.jsonl"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": utc_iso_now(), **record}
    line = json.dumps(row, ensure_ascii=False) + "\n"
    if os.name == "posix":
        fd = os.open(audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
    else:
        with open(audit_path, "a", encoding="utf-8") as fh:
            fh.write(line)


def _read_json_dict(path: Path, default_factory: Any) -> dict[str, Any]:
    if not path.is_file():
        return default_factory()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateValidationError(f"Corrupt JSON state in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise StateValidationError(f"Expected JSON object in {path}.")
    return raw


def _validate_credential_env(value: str, *, allow_empty: bool = True) -> str:
    clean = str(value or "").strip()
    if not clean:
        if allow_empty:
            return ""
        raise StateValidationError("credential_env must not be empty.")
    if not ENV_VAR_NAME_RE.fullmatch(clean):
        raise StateValidationError(
            "credential_env must be an uppercase env-var identifier (^[A-Z][A-Z0-9_]{2,63}$), never a raw key."
        )
    return clean


def _validate_endpoint_url(value: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise StateValidationError("endpoint must be a valid http:// or https:// URL.")
    if parsed.username or parsed.password:
        raise StateValidationError("endpoint must not embed userinfo credentials.")
    return clean


def validate_slug(slug: str) -> str:
    clean = str(slug or "").strip()
    if not SLUG_RE.fullmatch(clean) or clean == "old":
        raise StateValidationError(f"Invalid project slug: '{slug}'.")
    return clean


def _default_plugin_config() -> dict[str, Any]:
    return {
        "version": 1,
        "state_revision": 1,
        "poll_interval": "1m",
        "project_modes": {},
        "deep_research": {
            "credential_env": "ECOSYSTEM_RESEARCH_KEY",
            "daily_job_cap": 5,
            "timeout_seconds": 900,
            "auto_stage_notebook": True,
            "auto_commit_approved_plan": True,
        },
        "small_helper": {
            "mode": "off",
            "provider": "openai_compatible",
            "endpoint": "",
            "model_id": "",
            "credential_env": "",
            "max_output_tokens": 512,
            "timeout_seconds": 20,
        },
        "memory_router": {
            "mode": "off",
            "embedding_provider": "gemini",
            "embedding_model": "gemini-embedding-2",
            "embedding_dim": 768,
            "embedding_endpoint": "",
            "decision_model": "gemini-decision-1",
            "credential_env": "GEMINI_API_KEY",
        },
    }


class PluginConfigStore:
    """Revision-tracked configuration store persisted atomically to `plugin-config.json`."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "plugin-config.json"

    def load(self) -> dict[str, Any]:
        defaults = _default_plugin_config()
        if not self.path.is_file():
            return defaults
        data = _read_json_dict(self.path, _default_plugin_config)
        merged = {
            **defaults,
            **data,
            "deep_research": {
                **defaults["deep_research"],
                **(data.get("deep_research") if isinstance(data.get("deep_research"), dict) else {}),
            },
            "small_helper": {
                **defaults["small_helper"],
                **(data.get("small_helper") if isinstance(data.get("small_helper"), dict) else {}),
            },
            "memory_router": {
                **defaults["memory_router"],
                **(data.get("memory_router") if isinstance(data.get("memory_router"), dict) else {}),
            },
        }
        if not isinstance(merged.get("state_revision"), int) or merged["state_revision"] < 1:
            merged["state_revision"] = 1
        if merged.get("poll_interval") not in VALID_POLL_INTERVALS:
            merged["poll_interval"] = "1m"
        modes = merged.get("project_modes")
        merged["project_modes"] = {
            k: v
            for k, v in (modes.items() if isinstance(modes, dict) else [])
            if isinstance(k, str) and SLUG_RE.fullmatch(k) and v in VALID_PROJECT_MODES
        }
        return merged

    def _commit_with_revision(self, cfg: dict[str, Any], expected_revision: int) -> dict[str, Any]:
        current = self.load()
        if current["state_revision"] != expected_revision:
            raise StateConflictError(
                f"Config revision conflict: expected {expected_revision}, found {current['state_revision']}."
            )
        cfg["state_revision"] = expected_revision + 1
        cfg["updated_at"] = utc_iso_now()
        atomic_write_json(self.path, cfg)
        return cfg

    def set_poll_interval(self, interval: str, *, expected_revision: int) -> dict[str, Any]:
        if interval not in VALID_POLL_INTERVALS:
            raise StateValidationError(
                f"Invalid poll_interval '{interval}'. Expected one of {sorted(VALID_POLL_INTERVALS)}."
            )
        cfg = self.load()
        cfg["poll_interval"] = interval
        return self._commit_with_revision(cfg, expected_revision)

    def set_project_mode(
        self, project_slug: str, execution_mode: str, *, expected_revision: int
    ) -> dict[str, Any]:
        slug = validate_slug(project_slug)
        if execution_mode not in VALID_PROJECT_MODES:
            raise StateValidationError(
                f"Invalid execution_mode '{execution_mode}'. Expected 'review' or 'auto_branch'."
            )
        cfg = self.load()
        modes = dict(cfg.get("project_modes", {}))
        modes[slug] = execution_mode
        cfg["project_modes"] = modes
        return self._commit_with_revision(cfg, expected_revision)

    @staticmethod
    def normalize_helper_config(
        *,
        mode: str,
        provider: str,
        endpoint: str = "",
        model_id: str = "",
        credential_env: str = "",
        max_output_tokens: int = 512,
        timeout_seconds: int = 20,
    ) -> dict[str, Any]:
        """Validate and normalize small_helper settings at a single shared boundary."""
        if mode not in VALID_HELPER_MODES:
            raise StateValidationError(f"Invalid helper mode '{mode}'.")
        if provider not in VALID_HELPER_PROVIDERS:
            raise StateValidationError(f"Invalid helper provider '{provider}'.")
        clean_env = _validate_credential_env(credential_env, allow_empty=True)
        clean_endpoint = _validate_endpoint_url(endpoint)
        clean_model = str(model_id or "").strip()[:120]
        if any(ch in clean_model for ch in ("\n", "\r", "\x00")):
            raise StateValidationError("model_id must not contain control characters.")
        try:
            tokens_int = int(max_output_tokens)
            timeout_int = int(timeout_seconds)
        except (TypeError, ValueError) as exc:
            raise StateValidationError("max_output_tokens and timeout_seconds must be integers.") from exc
        if not (64 <= tokens_int <= 4096):
            raise StateValidationError("max_output_tokens must be between 64 and 4096.")
        if not (5 <= timeout_int <= 120):
            raise StateValidationError("timeout_seconds must be between 5 and 120.")
        return {
            "mode": mode,
            "provider": provider,
            "endpoint": clean_endpoint,
            "model_id": clean_model,
            "credential_env": clean_env,
            "max_output_tokens": tokens_int,
            "timeout_seconds": timeout_int,
        }

    def configure_helper(
        self,
        *,
        mode: str,
        provider: str,
        endpoint: str = "",
        model_id: str = "",
        credential_env: str = "",
        max_output_tokens: int = 512,
        timeout_seconds: int = 20,
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized = self.normalize_helper_config(
            mode=mode,
            provider=provider,
            endpoint=endpoint,
            model_id=model_id,
            credential_env=credential_env,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        cfg = self.load()
        cfg["small_helper"] = normalized
        return self._commit_with_revision(cfg, expected_revision)

    @staticmethod
    def normalize_memory_router_config(
        *,
        mode: str,
        embedding_provider: str = "gemini",
        embedding_model: str = "gemini-embedding-2",
        embedding_dim: int = 768,
        embedding_endpoint: str = "",
        decision_model: str = "gemini-decision-1",
        credential_env: str = "GEMINI_API_KEY",
    ) -> dict[str, Any]:
        """Validate and normalize v2.1 memory_router settings at a single shared boundary."""
        if mode not in VALID_MEMORY_ROUTER_MODES:
            raise StateValidationError(
                f"Invalid memory_router mode '{mode}'. Expected one of {sorted(VALID_MEMORY_ROUTER_MODES)}."
            )
        if embedding_provider not in VALID_EMBEDDING_PROVIDERS:
            raise StateValidationError(
                f"Invalid embedding_provider '{embedding_provider}'. Expected one of {sorted(VALID_EMBEDDING_PROVIDERS)}."
            )
        clean_emb_model = str(embedding_model or "gemini-embedding-2").strip()[:120]
        clean_dec_model = str(decision_model or "gemini-decision-1").strip()[:120]
        for label, val in (("embedding_model", clean_emb_model), ("decision_model", clean_dec_model)):
            if not val or any(ch in val for ch in ("\n", "\r", "\x00", "/", "..")):
                raise StateValidationError(f"{label} must be a valid model identifier without path/control chars.")
        try:
            dim_int = int(embedding_dim)
        except (TypeError, ValueError) as exc:
            raise StateValidationError("embedding_dim must be an integer.") from exc
        if not (128 <= dim_int <= 3072):
            raise StateValidationError("embedding_dim must be between 128 and 3072.")
        clean_endpoint = _validate_endpoint_url(embedding_endpoint)
        if embedding_provider == "openai_compatible" and mode != "off" and not clean_endpoint:
            raise StateValidationError("embedding_endpoint is required when embedding_provider='openai_compatible'.")
        clean_env = _validate_credential_env(credential_env, allow_empty=True)
        return {
            "mode": mode,
            "embedding_provider": embedding_provider,
            "embedding_model": clean_emb_model,
            "embedding_dim": dim_int,
            "embedding_endpoint": clean_endpoint,
            "decision_model": clean_dec_model,
            "credential_env": clean_env,
        }

    def configure_memory_router(
        self,
        *,
        mode: str,
        embedding_provider: str = "gemini",
        embedding_model: str = "gemini-embedding-2",
        embedding_dim: int = 768,
        embedding_endpoint: str = "",
        decision_model: str = "gemini-decision-1",
        credential_env: str = "GEMINI_API_KEY",
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized = self.normalize_memory_router_config(
            mode=mode,
            embedding_provider=embedding_provider,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            embedding_endpoint=embedding_endpoint,
            decision_model=decision_model,
            credential_env=credential_env,
        )
        cfg = self.load()
        cfg["memory_router"] = normalized
        return self._commit_with_revision(cfg, expected_revision)


class DispatchLedger:
    """3-strike exponential backoff & quarantine ledger (`dispatch-ledger.json`)."""

    def __init__(self, state_dir: Path) -> None:
        self.path = Path(state_dir) / "dispatch-ledger.json"

    @staticmethod
    def key(project_slug: str, plan_sha256: str) -> str:
        return f"{validate_slug(project_slug)}:{str(plan_sha256).strip()}"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "entries": {}}
        data = _read_json_dict(self.path, lambda: {"version": 1, "entries": {}})
        entries = data.get("entries")
        if not isinstance(entries, dict):
            entries = {}
        return {"version": 1, "entries": entries}

    def record_failure(
        self,
        project_slug: str,
        plan_sha256: str,
        error: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or utc_now()
        k = self.key(project_slug, plan_sha256)
        data = self.load()
        entry = dict(data["entries"].get(k) or {})
        strikes = int(entry.get("strikes", 0)) + 1
        status = "quarantined" if strikes >= QUARANTINE_STRIKES else "backoff"
        backoff_sec = BACKOFF_SECONDS_BY_STRIKE.get(strikes, 900)
        backoff_until = (ts + timedelta(seconds=backoff_sec)).isoformat()
        updated = {
            "project_slug": validate_slug(project_slug),
            "plan_sha256": str(plan_sha256).strip(),
            "strikes": strikes,
            "status": status,
            "backoff_until": None if status == "quarantined" else backoff_until,
            "last_error": str(error)[:400],
            "updated_at": ts.isoformat(),
        }
        data["entries"][k] = updated
        atomic_write_json(self.path, data)
        return updated

    def record_success(self, project_slug: str, plan_sha256: str, *, now: datetime | None = None) -> None:
        ts = now or utc_now()
        k = self.key(project_slug, plan_sha256)
        data = self.load()
        data["entries"][k] = {
            "project_slug": validate_slug(project_slug),
            "plan_sha256": str(plan_sha256).strip(),
            "strikes": 0,
            "status": "ok",
            "backoff_until": None,
            "last_error": None,
            "updated_at": ts.isoformat(),
        }
        atomic_write_json(self.path, data)

    def is_blocked(
        self, project_slug: str, plan_sha256: str, *, now: datetime | None = None
    ) -> tuple[bool, str | None]:
        k = self.key(project_slug, plan_sha256)
        entry = self.load()["entries"].get(k)
        if not isinstance(entry, dict):
            return False, None
        status = str(entry.get("status") or "")
        if status == "quarantined":
            return True, "quarantined"
        if status == "backoff":
            until_raw = entry.get("backoff_until")
            if isinstance(until_raw, str) and until_raw:
                try:
                    until_dt = datetime.fromisoformat(until_raw)
                    if (now or utc_now()) < until_dt:
                        return True, f"backoff_until:{until_raw}"
                except ValueError:
                    return False, None
        return False, None

    def reset_quarantine(self, project_slug: str, plan_sha256: str | None = None) -> int:
        slug = validate_slug(project_slug)
        data = self.load()
        cleared = 0
        for k, entry in list(data["entries"].items()):
            if not isinstance(entry, dict):
                continue
            if entry.get("project_slug") != slug:
                continue
            if plan_sha256 and entry.get("plan_sha256") != plan_sha256:
                continue
            if entry.get("status") in {"quarantined", "backoff"}:
                entry["strikes"] = 0
                entry["status"] = "ok"
                entry["backoff_until"] = None
                entry["last_error"] = None
                entry["updated_at"] = utc_iso_now()
                cleared += 1
        if cleared:
            atomic_write_json(self.path, data)
        return cleared

    def list_quarantined(self) -> list[dict[str, Any]]:
        return [
            entry
            for entry in self.load()["entries"].values()
            if isinstance(entry, dict) and entry.get("status") == "quarantined"
        ]


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _linux_proc_starttime(pid: int) -> str | None:
    stat_path = Path(f"/proc/{pid}/stat")
    if not stat_path.is_file():
        return None
    try:
        text = stat_path.read_text(encoding="utf-8", errors="replace")
        rparen = text.rfind(")")
        if rparen < 0:
            return None
        fields = text[rparen + 2 :].split()
        # Field index 19 after comm corresponds to starttime (field 22 overall).
        return fields[19] if len(fields) > 19 else None
    except OSError:
        return None


class ProcessLeaseManager:
    """Single-build-per-project lease tracker with dead-PID pruning."""

    def __init__(self, state_dir: Path) -> None:
        self.locks_dir = Path(state_dir) / "locks"

    def _lease_path(self, slug: str) -> Path:
        return self.locks_dir / f"lease-{validate_slug(slug)}.json"

    def prune_dead_leases(self) -> int:
        if not self.locks_dir.is_dir():
            return 0
        pruned = 0
        for p in sorted(self.locks_dir.glob("lease-*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                p.unlink(missing_ok=True)
                pruned += 1
                continue
            pid = int(data.get("pid", 0)) if isinstance(data, dict) else 0
            recorded_start = data.get("proc_starttime") if isinstance(data, dict) else None
            alive = _pid_alive(pid)
            if alive and recorded_start is not None:
                cur_start = _linux_proc_starttime(pid)
                if cur_start is not None and cur_start != recorded_start:
                    alive = False
            if not alive:
                p.unlink(missing_ok=True)
                pruned += 1
        return pruned

    def acquire(self, project_slug: str, task_id: str) -> dict[str, Any]:
        slug = validate_slug(project_slug)
        self.prune_dead_leases()
        path = self._lease_path(slug)
        if path.is_file():
            existing = _read_json_dict(path, dict)
            raise StateConflictError(
                f"Active build lease already exists for '{slug}' (task={existing.get('task_id')}, pid={existing.get('pid')})."
            )
        pid = os.getpid()
        lease = {
            "project_slug": slug,
            "task_id": str(task_id),
            "pid": pid,
            "proc_starttime": _linux_proc_starttime(pid),
            "acquired_at": utc_iso_now(),
        }
        atomic_write_json(path, lease)
        return lease

    def release(self, project_slug: str, task_id: str | None = None) -> bool:
        path = self._lease_path(project_slug)
        if not path.is_file():
            return False
        if task_id is not None:
            data = _read_json_dict(path, dict)
            if data.get("task_id") != task_id:
                return False
        path.unlink(missing_ok=True)
        return True


class MutationApprovalStore:
    """In-memory single-use TTL approval tokens binding state_revision + projects_json_sha256."""

    def __init__(self, ttl_seconds: int = 300) -> None:
        self.ttl_seconds = ttl_seconds
        self._pending: dict[str, dict[str, Any]] = {}

    def _evict_expired(self, now: datetime) -> None:
        for token, item in list(self._pending.items()):
            if now >= item["expires_dt"]:
                self._pending.pop(token, None)
        while len(self._pending) >= MAX_PENDING_APPROVALS:
            oldest_key = next(iter(self._pending))
            self._pending.pop(oldest_key, None)

    def create_preview(
        self,
        *,
        action: str,
        payload: dict[str, Any],
        state_revision: int,
        projects_json_sha256: str,
        summary: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or utc_now()
        self._evict_expired(ts)
        approval_id = f"apr_{secrets.token_urlsafe(12)}"
        expires_dt = ts + timedelta(seconds=self.ttl_seconds)
        record = {
            "approval_id": approval_id,
            "action": action,
            "payload": payload,
            "state_revision": state_revision,
            "projects_json_sha256": projects_json_sha256,
            "summary": summary,
            "created_at": ts.isoformat(),
            "expires_at": expires_dt.isoformat(),
            "expires_dt": expires_dt,
        }
        self._pending[approval_id] = record
        return {
            "approval_id": approval_id,
            "action": action,
            "summary": summary,
            "state_revision": state_revision,
            "projects_json_sha256": projects_json_sha256,
            "expires_at": expires_dt.isoformat(),
        }

    def consume(
        self,
        approval_id: str,
        *,
        current_revision: int,
        current_projects_sha256: str,
        expected_revision: int | None = None,
        expected_projects_sha256: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or utc_now()
        self._evict_expired(ts)
        rec = self._pending.pop(str(approval_id or "").strip(), None)
        if rec is None:
            raise StateConflictError("Approval token is missing, expired, or already used.")
        if ts >= rec["expires_dt"]:
            raise StateConflictError("Approval token expired; preview the action again.")
        if rec["state_revision"] != current_revision:
            raise StateConflictError(
                f"Stale UI state_revision ({rec['state_revision']} != {current_revision}); reload state and retry."
            )
        if rec["projects_json_sha256"] != current_projects_sha256:
            raise StateConflictError(
                "projects.json changed on disk since preview; reload state and retry."
            )
        if expected_revision is not None and expected_revision != current_revision:
            raise StateConflictError(
                f"Caller expected_revision mismatch ({expected_revision} != {current_revision})."
            )
        if expected_projects_sha256 is not None and expected_projects_sha256 != current_projects_sha256:
            raise StateConflictError("Caller expected_projects_sha256 mismatch.")
        return rec


class UiPrefsStore:
    """Plugin-private UI view preferences persisted in `${PLUGIN_DATA}/ui-state.json`."""

    def __init__(self, plugin_data_dir: Path) -> None:
        self.path = Path(plugin_data_dir) / "ui-state.json"

    def load(self) -> dict[str, Any]:
        defaults = {"active_tab": "projects", "selected_project": "", "updated_at": None}
        if not self.path.is_file():
            return defaults
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return defaults
        if not isinstance(data, dict):
            return defaults
        tab = str(data.get("active_tab") or "projects")
        if tab not in VALID_UI_TABS:
            tab = "projects"
        sel = str(data.get("selected_project") or "")
        if sel and not SLUG_RE.fullmatch(sel):
            sel = ""
        return {"active_tab": tab, "selected_project": sel, "updated_at": data.get("updated_at")}

    def save(self, *, active_tab: str, selected_project: str = "") -> dict[str, Any]:
        if active_tab not in VALID_UI_TABS:
            raise StateValidationError(f"Invalid UI tab '{active_tab}'.")
        clean_sel = str(selected_project or "").strip()
        if clean_sel:
            clean_sel = validate_slug(clean_sel)
        payload = {
            "active_tab": active_tab,
            "selected_project": clean_sel,
            "updated_at": utc_iso_now(),
        }
        atomic_write_json(self.path, payload)
        return payload
