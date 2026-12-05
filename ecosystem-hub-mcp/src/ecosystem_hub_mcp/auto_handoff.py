"""Zero-token cross-platform Auto-Handoff runner, Antigravity wake gate, and schedule renderers."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .git_backends import GitHubRepoBackend, HFDatasetBackend
from .linter import LINE_SEP_RE, LintError
from .storage import GCSBackend, LocalFilesystemBackend
from .sync import (
    _default_registry_path,
    load_project_registry,
    run_vault_doc_check,
    sync_gcs_to_local,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

VALID_WAKE_MODES = frozenset({"none", "review"})
VALID_SCHEDULE_TARGETS = frozenset({"antigravity-sidecar", "systemd", "launchd", "windows-task"})


class NonBlockingFileLock:
    """Cross-platform non-blocking advisory lock (`fcntl.flock` / `msvcrt.locking`)."""

    def __init__(self, lock_path: str | Path) -> None:
        self.lock_path = Path(lock_path)
        self.acquired = False
        self._fh: Any = None

    def __enter__(self) -> NonBlockingFileLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.lock_path, "a+", encoding="utf-8")
        try:
            if os.name == "nt":
                self._fh.seek(0, os.SEEK_END)
                if self._fh.tell() == 0:
                    self._fh.write("0")
                    self._fh.flush()
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.acquired = True
        except (BlockingIOError, OSError):
            self.acquired = False
            self._fh.close()
            self._fh = None
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        if self._fh is None:
            return
        try:
            if self.acquired:
                if os.name == "nt":
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.acquired = False
            self._fh.close()
            self._fh = None


def default_state_dir(explicit: str | Path | None = None) -> Path:
    """Resolve persistent Auto-Handoff state directory (`etags.json`, lock, JSONL audit)."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("ECOSYSTEM_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".config" / "google-ecosystem" / "state").resolve()


def _detect_iana_timezone(explicit_tz: str | None = None) -> str:
    """Resolve an IANA zone name (e.g. `Asia/Manila` or `UTC`) for Antigravity CRON_TZ."""
    for candidate in (explicit_tz, os.environ.get("TZ"), os.environ.get("HANDOFF_TZ")):
        if isinstance(candidate, str) and candidate.strip() and "/" in candidate:
            try:
                ZoneInfo(candidate.strip())
                return candidate.strip()
            except ZoneInfoNotFoundError:
                pass
    localtime = Path("/etc/localtime")
    if localtime.is_symlink():
        target = str(localtime.resolve()).replace("\\", "/")
        if "/zoneinfo/" in target:
            zone = target.split("/zoneinfo/", 1)[1]
            try:
                ZoneInfo(zone)
                return zone
            except ZoneInfoNotFoundError:
                pass
    return "UTC"


def _load_woken_receipts(jsonl_path: Path) -> set[tuple[str, str]]:
    """Return `(project_slug, plan_sha256)` pairs already woken successfully."""
    receipts: set[tuple[str, str]] = set()
    if not jsonl_path.is_file():
        return receipts
    try:
        lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return receipts
    for raw in lines:
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("woken") is True:
            slug = str(row.get("project_slug") or "").strip()
            digest = str(row.get("plan_sha256") or "").strip()
            if slug and digest:
                receipts.add((slug, digest))
    return receipts


def _append_audit_record(jsonl_path: Path, record: dict[str, Any]) -> None:
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    if os.name == "posix":
        fd = os.open(jsonl_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
    else:
        with open(jsonl_path, "a", encoding="utf-8") as fh:
            fh.write(line)


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _group_canonical_hubs(registry: dict[str, dict[str, Any]]) -> list[tuple[str, str, list[str]]]:
    """Deduplicate canonical projects by `(handoff_mode, target_hub)`."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for slug, entry in sorted(registry.items()):
        if not isinstance(entry, dict) or entry.get("alias_of"):
            continue
        mode = str(entry.get("handoff_mode") or "").strip()
        if mode in {"1A-github", "1A-hf"}:
            target = str(entry.get("hub_repo") or "").strip()
        elif mode == "1A-cloudrun":
            target = str(entry.get("handoff_bucket") or os.environ.get("HANDOFF_GCS_BUCKET", "")).strip()
        else:
            continue
        if not target:
            continue
        grouped.setdefault((mode, target), []).append(slug)
    return [(mode, target, slugs) for (mode, target), slugs in grouped.items()]


def _find_agentapi_bin() -> str | None:
    """Locate `agentapi` on PATH or inside `$HOME/.gemini/antigravity/bin`."""
    on_path = shutil.which("agentapi")
    if on_path:
        return on_path
    exe_name = "agentapi.exe" if os.name == "nt" else "agentapi"
    fallback = Path.home() / ".gemini" / "antigravity" / "bin" / exe_name
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def _is_safe_readonly_grant_dir(raw_path: str) -> str | None:
    """Resolve and validate a directory path suitable for an unattended `read_file(...)` grant."""
    if not isinstance(raw_path, str):
        return None
    stripped = raw_path.strip()
    if not stripped:
        return None
    if any(ch in stripped for ch in ("*", "(", ")", "\x00")) or LINE_SEP_RE.search(stripped):
        return None
    resolved = os.path.realpath(os.path.expanduser(stripped))
    if not resolved or any(ch in resolved for ch in ("*", "(", ")", "\x00")) or LINE_SEP_RE.search(resolved):
        return None
    path_obj = Path(resolved)
    if path_obj == path_obj.parent:
        return None
    if path_obj == Path.home().resolve():
        return None
    return resolved


def _collect_readonly_access_grants(registry_path: str | None = None) -> list[str]:
    """Build sorted, deduplicated read-only `read_file(...)` grants for canonical projects."""
    registry = load_project_registry(registry_path)
    safe_dirs: set[str] = set()
    for entry in registry.values():
        if not isinstance(entry, dict) or entry.get("alias_of"):
            continue
        raw_repo = str(entry.get("repo") or "").strip()
        safe_repo = _is_safe_readonly_grant_dir(raw_repo) if raw_repo else None
        if safe_repo:
            safe_dirs.add(safe_repo)

        vault = str(entry.get("vault") or "").strip()
        raw_handoff_dir = str(entry.get("handoff_dir") or "").strip()
        is_no_obsidian = (entry.get("obsidian_enabled") is False) or (not vault and bool(raw_handoff_dir))

        candidate_handoff: str | None = None
        if is_no_obsidian:
            if raw_handoff_dir:
                expanded_hd = os.path.expanduser(raw_handoff_dir)
                if os.path.isabs(expanded_hd):
                    candidate_handoff = raw_handoff_dir
                elif safe_repo:
                    candidate_handoff = os.path.join(safe_repo, expanded_hd)
            elif safe_repo:
                candidate_handoff = os.path.join(safe_repo, ".handoff")
        elif vault:
            safe_vault = _is_safe_readonly_grant_dir(vault)
            if safe_vault:
                candidate_handoff = os.path.join(safe_vault, "_Handoff")

        if candidate_handoff:
            safe_hd = _is_safe_readonly_grant_dir(candidate_handoff)
            if safe_hd:
                safe_dirs.add(safe_hd)

    return [f"read_file({d})" for d in sorted(safe_dirs)]


def _default_wake_runner(cmd: list[str], *, cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _sanitize_slug(raw_slug: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", raw_slug.lower()).strip("-")
    return cleaned or "project"


def _sanitize_single_line(raw: str) -> str:
    return LINE_SEP_RE.sub(" ", raw).strip()


def _build_default_backend(
    mode: str,
    target: str,
    *,
    etag_cache_path: Path,
    require_private: bool,
) -> Any:
    if mode == "1A-github":
        return GitHubRepoBackend(
            target,
            etag_cache_path=etag_cache_path,
            require_private=require_private,
        )
    if mode == "1A-hf":
        return HFDatasetBackend(target)
    if mode == "1A-cloudrun":
        return GCSBackend(bucket_name=target, prefix="_Handoff")
    raise ValueError(f"Unsupported hub mode '{mode}'.")


def run_auto_pull(
    *,
    wake: str = "none",
    registry_path: str | None = None,
    state_dir: str | Path | None = None,
    dry_run: bool = False,
    allow_public_hub: bool = False,
    backend_factory: Callable[..., Any] | None = None,
    doc_checker: Callable[..., tuple[int, str]] | None = None,
    wake_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Run one zero-token Auto-Handoff poll tick across deduplicated hubs in `projects.json`."""
    if wake not in VALID_WAKE_MODES:
        raise ValueError(f"Unsupported wake mode '{wake}'. Expected one of {sorted(VALID_WAKE_MODES)}.")

    resolved_state = default_state_dir(state_dir)
    lock_path = resolved_state / "auto-handoff.lock"
    audit_path = resolved_state / "auto-handoff.jsonl"
    etag_cache_path = None if dry_run else (resolved_state / "etags.json")

    def _run_locked() -> dict[str, Any]:
        reg_path = _default_registry_path(registry_path)
        registry = load_project_registry(reg_path)
        hub_groups = _group_canonical_hubs(registry)

        make_backend = backend_factory or (
            lambda mode, target: _default_build_backend(
                mode,
                target,
                etag_cache_path=etag_cache_path,
                require_private=not allow_public_hub,
            )
        )
        run_check = doc_checker or run_vault_doc_check
        exec_wake = wake_runner or _default_wake_runner

        overall_ok = True
        hub_reports: list[dict[str, Any]] = []
        wake_candidates: list[dict[str, Any]] = []

        for mode, target, project_slugs in hub_groups:
            hub_label = f"{mode}:{target}"
            try:
                backend = make_backend(mode, target)
                prelisted: list[str] | None = None
                if mode == "1A-github":
                    prelisted = backend.list_inbox_plans()
                    if getattr(backend, "last_tree_not_modified", False):
                        hub_reports.append(
                            {
                                "hub": hub_label,
                                "projects": project_slugs,
                                "status": "not_modified_304",
                                "landed": 0,
                            }
                        )
                        continue
                    if not prelisted:
                        hub_reports.append(
                            {
                                "hub": hub_label,
                                "projects": project_slugs,
                                "status": "polled",
                                "landed": 0,
                                "skipped_delegated": 0,
                                "skipped_concurrent": 0,
                                "unmatched": 0,
                                "rejected": 0,
                            }
                        )
                        continue

                anchor_dir = str((resolved_state / "scratch-local-handoff").resolve())
                local_anchor = LocalFilesystemBackend(anchor_dir, create_dirs=False)
                sync_res = sync_gcs_to_local(
                    backend,
                    local_anchor,
                    status_filter="approved",
                    dry_run=dry_run,
                    include_inbox=True,
                    registry_path=reg_path,
                    consumer="antigravity",
                    prelisted_inbox=prelisted,
                )
            except LintError as exc:
                overall_ok = False
                err_msg = str(exc)
                hub_reports.append(
                    {"hub": hub_label, "projects": project_slugs, "status": "hub_error", "error": err_msg}
                )
                if not dry_run:
                    _append_audit_record(
                        audit_path,
                        {
                            "ts": _utc_iso_now(),
                            "project_slug": None,
                            "hub": hub_label,
                            "plan_file": None,
                            "plan_sha256": None,
                            "action": "hub_error",
                            "wake_mode": wake,
                            "woken": False,
                            "error": err_msg,
                        },
                    )
                continue

            # If any inbox item remained unmatched, clear ETag so initializing the project unblocks next tick.
            if sync_res.get("unmatched_projects") and hasattr(backend, "_invalidate_etag_cache"):
                backend._invalidate_etag_cache()

            landed_items = list(sync_res.get("landed_details", []))
            dir_passed: dict[str, bool] = {}
            dir_outputs: dict[str, str] = {}
            if not dry_run and landed_items:
                plain_dirs = set(sync_res.get("touched_plain_dirs") or [])
                touched_dirs = sorted(
                    {item["dest_dir"] for item in landed_items if item.get("dest_dir")}
                )
                for dest_dir in touched_dirs:
                    code, doc_out = (
                        run_check(dest_dir, plain_folder=True)
                        if dest_dir in plain_dirs
                        else run_check(dest_dir)
                    )
                    dir_passed[dest_dir] = code == 0
                    dir_outputs[dest_dir] = doc_out
                    if code != 0:
                        overall_ok = False

            if not dry_run:
                for item in landed_items:
                    dest_dir = str(item.get("dest_dir") or "")
                    check_ok = dir_passed.get(dest_dir, True)
                    _append_audit_record(
                        audit_path,
                        {
                            "ts": _utc_iso_now(),
                            "project_slug": item.get("project_slug"),
                            "hub": hub_label,
                            "plan_file": item.get("to"),
                            "plan_sha256": item.get("sha256"),
                            "action": "synced_local" if check_ok else "doc_check_failed",
                            "wake_mode": wake,
                            "woken": False,
                            "error": None if check_ok else dir_outputs.get(dest_dir),
                        },
                    )
                    if check_ok and item.get("changed", True):
                        wake_candidates.append({**item, "hub": hub_label})

            hub_reports.append(
                {
                    "hub": hub_label,
                    "projects": project_slugs,
                    "status": "polled",
                    "landed": len(landed_items),
                    "skipped_delegated": len(sync_res.get("skipped_delegated", [])),
                    "skipped_concurrent": len(sync_res.get("skipped_concurrent", [])),
                    "unmatched": len(sync_res.get("unmatched_projects", [])),
                    "rejected": len(sync_res.get("rejected", [])),
                }
            )

        woken_reports: list[dict[str, Any]] = []
        if wake == "review" and not dry_run and wake_candidates:
            already_woken = _load_woken_receipts(audit_path)
            by_project: dict[str, list[dict[str, Any]]] = {}
            for item in wake_candidates:
                slug = str(item.get("project_slug") or "").strip()
                digest = str(item.get("sha256") or "").strip()
                if not slug or not digest or (slug, digest) in already_woken:
                    continue
                by_project.setdefault(slug, []).append(item)

            for slug, batch in by_project.items():
                safe_slug = _sanitize_slug(slug)
                repo_path = str(batch[0].get("repo") or "").strip()
                hub_label = str(batch[0].get("hub") or "")
                plan_paths = [_sanitize_single_line(str(it["path"])) for it in batch if it.get("path")]

                error_msg: str | None = None
                agentapi_bin = _find_agentapi_bin()
                if not repo_path or not os.path.isdir(repo_path):
                    error_msg = f"Target repository directory missing for '{slug}': {repo_path}"
                elif agentapi_bin is None and wake_runner is None:
                    error_msg = "agentapi executable not found on PATH (run inside Antigravity sidecar)."
                else:
                    cmd_bin = agentapi_bin or "agentapi"
                    safe_title = _sanitize_single_line(f"Review handoff plans for {safe_slug}")
                    safe_repo = _sanitize_single_line(os.path.realpath(os.path.expanduser(repo_path)))
                    agents_path = _sanitize_single_line(os.path.join(safe_repo, "AGENTS.md"))
                    joined_paths = ", ".join(plan_paths)
                    prompt = _sanitize_single_line(
                        f"Review newly landed handoff plan(s) for {safe_slug} in {safe_repo}: {joined_paths}. "
                        f"Read each plan (and {agents_path} if present) using read_file only (do not run shell commands or modify files), "
                        "summarize ordered steps and risks, and wait for human approval before modifying repository files."
                    )
                    try:
                        proc = exec_wake(
                            [cmd_bin, "new-conversation", "--title", safe_title, "--", prompt],
                            cwd=repo_path,
                        )
                        if proc.returncode != 0:
                            detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                            error_msg = f"agentapi exited {proc.returncode}: {detail}"
                    except (OSError, subprocess.SubprocessError) as exc:
                        error_msg = f"agentapi failed: {exc}"

                succeeded = error_msg is None
                for it in batch:
                    _append_audit_record(
                        audit_path,
                        {
                            "ts": _utc_iso_now(),
                            "project_slug": slug,
                            "hub": it.get("hub", hub_label),
                            "plan_file": it.get("to"),
                            "plan_sha256": it.get("sha256"),
                            "action": "woken_review" if succeeded else "wake_error",
                            "wake_mode": wake,
                            "woken": succeeded,
                            "error": error_msg,
                        },
                    )
                woken_reports.append(
                    {
                        "project_slug": slug,
                        "plans": [it.get("to") for it in batch],
                        "woken": succeeded,
                        "error": error_msg,
                    }
                )

        return {
            "ok": overall_ok,
            "status": "completed",
            "wake": wake,
            "dry_run": dry_run,
            "state_dir": str(resolved_state),
            "hubs": hub_reports,
            "woken": woken_reports,
        }

    if dry_run:
        return _run_locked()

    with NonBlockingFileLock(lock_path) as lock:
        if not lock.acquired:
            return {
                "ok": True,
                "status": "locked_skipped",
                "wake": wake,
                "dry_run": dry_run,
                "hubs": [],
                "woken": [],
            }
        return _run_locked()


def _default_build_backend(
    mode: str,
    target: str,
    *,
    etag_cache_path: Path,
    require_private: bool,
) -> Any:
    return _build_default_backend(
        mode,
        target,
        etag_cache_path=etag_cache_path,
        require_private=require_private,
    )


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_auto_handoff_schedule(
    *,
    target: str,
    wake: str = "none",
    interval_minutes: int = 5,
    tz_name: str | None = None,
    install: bool = False,
    config_dir: str | Path | None = None,
    registry_path: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Render (and optionally install) Mode 1 / Mode 2 cross-platform schedule templates."""
    if target not in VALID_SCHEDULE_TARGETS:
        raise ValueError(
            f"Unsupported schedule target '{target}'. Expected one of {sorted(VALID_SCHEDULE_TARGETS)}."
        )
    if wake not in VALID_WAKE_MODES:
        raise ValueError(f"Unsupported wake mode '{wake}'. Expected one of {sorted(VALID_WAKE_MODES)}.")
    if interval_minutes < 1 or interval_minutes > 59:
        raise ValueError("interval_minutes must be between 1 and 59.")
    if wake == "review" and target != "antigravity-sidecar":
        raise ValueError(
            "Mode 2 (--wake review) requires --target antigravity-sidecar; OS schedulers support Mode 1 (--wake none) only."
        )

    uv_bin = shutil.which("uv") or "uv"
    hub_mcp_dir = str(Path(__file__).resolve().parents[2])
    iana_tz = _detect_iana_timezone(tz_name)
    files: dict[str, str] = {}
    notes: list[str] = []

    if target == "antigravity-sidecar":
        display_name = "Ecosystem Hub Auto-Handoff" if wake == "review" else "Ecosystem Hub Auto-Sync"
        payload: dict[str, Any] = {
            "display_name": display_name,
            "description": (
                "Zero-token Hub poller that pulls approved plans and opens one consolidated review conversation per project."
                if wake == "review"
                else "Zero-token background poller syncing approved Hub plans every 5 minutes."
            ),
            "builtin": "schedule",
            "restart_policy": "always",
            "args": [
                f"CRON_TZ={iana_tz} */{interval_minutes} * * * *",
                uv_bin,
                "--directory",
                hub_mcp_dir,
                "run",
                "--frozen",
                "--python",
                "3.12",
                "handoff-sync",
                "auto-pull",
                "--wake",
                wake,
            ],
        }
        if wake == "review":
            payload["agent_permissions"] = {
                "access_grants": _collect_readonly_access_grants(registry_path),
            }
        base_cfg = (
            Path(config_dir).expanduser().resolve()
            if config_dir is not None
            else (Path.home() / ".gemini" / "config").resolve()
        )
        sidecar_path = base_cfg / "sidecars" / "hub-watcher" / "sidecar.json"
        files[str(sidecar_path)] = json.dumps(payload, indent=2) + "\n"
        notes.append(
            f"Open Antigravity Automations (sidecar://dashboard) and enable '{display_name}'"
            + (" (with a bound projectId for Mode 2 agentapi new-conversation)." if wake == "review" else ".")
        )
    elif target == "systemd":
        base_dir = (
            Path(config_dir).expanduser().resolve()
            if config_dir is not None
            else (Path.home() / ".config" / "systemd" / "user").resolve()
        )
        exec_cmd = " ".join(
            shlex.quote(part)
            for part in [
                uv_bin,
                "--directory",
                hub_mcp_dir,
                "run",
                "--frozen",
                "--python",
                "3.12",
                "handoff-sync",
                "auto-pull",
                "--wake",
                "none",
            ]
        )
        service_txt = (
            "[Unit]\n"
            "Description=Google Ecosystem Zero-Token Hub Auto-Pull\n"
            "After=network-online.target\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart={exec_cmd}\n\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )
        timer_txt = (
            "[Unit]\n"
            "Description=Run Google Ecosystem Hub Auto-Pull every "
            f"{interval_minutes} minutes\n\n"
            "[Timer]\n"
            "OnBootSec=1m\n"
            f"OnUnitActiveSec={interval_minutes}m\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )
        files[str(base_dir / "google-ecosystem-auto-handoff.service")] = service_txt
        files[str(base_dir / "google-ecosystem-auto-handoff.timer")] = timer_txt
        notes.append("Run: systemctl --user daemon-reload && systemctl --user enable --now google-ecosystem-auto-handoff.timer")
    elif target == "launchd":
        base_dir = (
            Path(config_dir).expanduser().resolve()
            if config_dir is not None
            else (Path.home() / "Library" / "LaunchAgents").resolve()
        )
        args_xml = "\n".join(
            f"    <string>{_xml_escape(part)}</string>"
            for part in [
                uv_bin,
                "--directory",
                hub_mcp_dir,
                "run",
                "--frozen",
                "--python",
                "3.12",
                "handoff-sync",
                "auto-pull",
                "--wake",
                "none",
            ]
        )
        plist_txt = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n'
            "<dict>\n"
            "  <key>Label</key>\n"
            "  <string>io.google-ecosystem.auto-handoff</string>\n"
            "  <key>ProgramArguments</key>\n"
            "  <array>\n"
            f"{args_xml}\n"
            "  </array>\n"
            "  <key>StartInterval</key>\n"
            f"  <integer>{interval_minutes * 60}</integer>\n"
            "  <key>RunAtLoad</key>\n"
            "  <true/>\n"
            "</dict>\n"
            "</plist>\n"
        )
        files[str(base_dir / "io.google-ecosystem.auto-handoff.plist")] = plist_txt
        notes.append("Run: launchctl load -w ~/Library/LaunchAgents/io.google-ecosystem.auto-handoff.plist")
    elif target == "windows-task":
        base_dir = (
            Path(config_dir).expanduser().resolve()
            if config_dir is not None
            else (Path.home() / ".config" / "google-ecosystem" / "schedules").resolve()
        )
        ps_args = (
            f'--directory "{hub_mcp_dir}" run --frozen --python 3.12 '
            "handoff-sync auto-pull --wake none"
        )
        ps1_txt = (
            "$action = New-ScheduledTaskAction `\n"
            f'  -Execute "{uv_bin}" `\n'
            f"  -Argument '{ps_args}'\n"
            "$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) "
            f"-RepetitionInterval (New-TimeSpan -Minutes {interval_minutes})\n"
            'Register-ScheduledTask -TaskName "GoogleEcosystemAutoHandoff" '
            "-Action $action -Trigger $trigger -Force\n"
        )
        files[str(base_dir / "install-auto-handoff.ps1")] = ps1_txt
        notes.append("Run PowerShell as current user on Windows to register GoogleEcosystemAutoHandoff.")

    installed_paths: list[str] = []
    if install and not dry_run:
        for file_path_str, content in files.items():
            out_path = Path(file_path_str)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(content, encoding="utf-8")
            installed_paths.append(str(out_path))

    return {
        "target": target,
        "wake": wake,
        "interval_minutes": interval_minutes,
        "timezone": iana_tz,
        "installed": bool(install and not dry_run),
        "installed_paths": installed_paths,
        "files": files,
        "notes": notes,
    }
