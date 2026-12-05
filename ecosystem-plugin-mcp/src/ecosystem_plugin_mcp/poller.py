"""Configurable dual-ETag poller bridge, local inbox reader, and Track B detour prompt builder."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any

from ecosystem_hub_mcp.auto_handoff import (
    render_auto_handoff_schedule,
    run_auto_pull,
)
from ecosystem_hub_mcp.linter import FRONTMATTER_RE, LintError, parse_frontmatter_fields
from ecosystem_hub_mcp.sync import _default_registry_path, load_project_registry

from .state import (
    DispatchLedger,
    JOB_ID_RE,
    StateValidationError,
    file_sha256,
    resolve_state_dir,
    validate_slug,
)

POLL_INTERVAL_MINUTES: dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
}
MAX_LOG_CHUNK_BYTES = 32 * 1024


def token_fingerprint(token: str) -> str:
    """Return a short non-secret fingerprint for scoping ETag cache keys per active token."""
    clean = str(token or "").strip()
    if not clean:
        return "anon"
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()[:12]


def scoped_etag_key(kind: str, hub_repo: str, branch: str, token_fp: str) -> str:
    """Build deterministic token-scoped ETag cache key (`kind:repo:branch:token_fp`)."""
    return f"{kind}:{hub_repo}:{branch}:{token_fp}"


def load_canonical_projects(
    registry_path: str | None = None,
) -> tuple[str, str, dict[str, dict[str, Any]]]:
    """Return `(resolved_path, sha256, canonical_projects)` skipping alias entries."""
    reg_path = _default_registry_path(registry_path)
    reg_sha = file_sha256(reg_path)
    if not os.path.isfile(reg_path):
        return reg_path, reg_sha, {}
    raw_projects = load_project_registry(reg_path)
    canonical = {
        slug: entry
        for slug, entry in sorted(raw_projects.items())
        if isinstance(entry, dict) and not entry.get("alias_of")
    }
    return reg_path, reg_sha, canonical


def _project_handoff_dir(entry: dict[str, Any]) -> Path | None:
    if entry.get("obsidian_enabled") is False or entry.get("handoff_dir"):
        raw_dir = str(entry.get("handoff_dir") or "").strip()
        if raw_dir:
            return Path(raw_dir).expanduser().resolve()
        repo = str(entry.get("repo") or "").strip()
        return (Path(repo).expanduser().resolve() / ".handoff") if repo else None
    vault = str(entry.get("vault") or "").strip()
    if not vault:
        return None
    return Path(vault).expanduser().resolve() / "_Handoff"


def list_local_handoff_notes(
    canonical_projects: dict[str, dict[str, Any]],
    *,
    limit_per_project: int = 20,
) -> list[dict[str, Any]]:
    """Scan local `_Handoff/` / `.handoff/` directories without crossing symlinks or `old/`."""
    notes: list[dict[str, Any]] = []
    seen_dirs: dict[Path, list[str]] = {}
    for slug, entry in canonical_projects.items():
        hdir = _project_handoff_dir(entry)
        if hdir is not None and hdir.is_dir():
            seen_dirs.setdefault(hdir, []).append(slug)

    for hdir, slugs_for_dir in seen_dirs.items():
        tag_map = {
            str(canonical_projects[s].get("tag") or "").upper(): s for s in slugs_for_dir
        }
        try:
            candidates = sorted(
                hdir.iterdir(),
                key=lambda p: p.stat().st_mtime if p.is_file() else 0.0,
                reverse=True,
            )
        except OSError:
            continue

        count = 0
        for p in candidates:
            if count >= limit_per_project * max(len(slugs_for_dir), 1):
                break
            if p.is_symlink() or not p.is_file() or p.suffix.lower() != ".md":
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            fm = parse_frontmatter_fields(text) if FRONTMATTER_RE.match(text) else {}
            note_slug = str(fm.get("project_slug") or "").strip()
            if not note_slug:
                prefix = p.name.split(" ", 1)[0].upper() if " " in p.name else ""
                note_slug = tag_map.get(prefix, "")
            if note_slug and note_slug not in slugs_for_dir:
                continue
            resolved_slug = note_slug or (slugs_for_dir[0] if len(slugs_for_dir) == 1 else "")
            if not resolved_slug:
                continue
            stat = p.stat()
            notes.append(
                {
                    "project_slug": resolved_slug,
                    "filename": p.name,
                    "path": str(p),
                    "file_uri": p.resolve().as_uri(),
                    "title": str(fm.get("title") or p.stem),
                    "status": str(fm.get("status") or "unknown").lower(),
                    "updated": str(fm.get("updated") or ""),
                    "handler": str(fm.get("handler") or "antigravity"),
                    "bytes": stat.st_size,
                    "mtime": int(stat.st_mtime),
                }
            )
            count += 1

    notes.sort(key=lambda item: (item["mtime"], item["filename"]), reverse=True)
    return notes


def read_last_poll_summary(state_dir: Path) -> dict[str, Any]:
    """Read tail metadata from `auto-handoff.jsonl` without loading huge logs into memory."""
    jsonl_path = Path(state_dir) / "auto-handoff.jsonl"
    if not jsonl_path.is_file():
        return {"last_event_ts": None, "total_events": 0, "recent": []}
    try:
        lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"last_event_ts": None, "total_events": 0, "recent": []}
    recent: list[dict[str, Any]] = []
    for raw in lines[-10:]:
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            recent.append(row)
    last_ts = recent[-1].get("ts") if recent else None
    return {"last_event_ts": last_ts, "total_events": len(lines), "recent": recent[-5:]}


def sync_now(
    *,
    registry_path: str | None = None,
    state_dir: str | Path | None = None,
    project_slug: str = "",
    dry_run: bool = False,
    backend_factory: Any = None,
) -> dict[str, Any]:
    """Execute one non-blocking dual-ETag poll pass (`wake='none'`, 0 AI tokens)."""
    if project_slug:
        validate_slug(project_slug)
    resolved_state = resolve_state_dir(state_dir)
    started = time.monotonic()

    # Delegate directly to run_auto_pull, which owns NonBlockingFileLock (no TOCTOU double-lock).
    result = run_auto_pull(
        wake="none",
        registry_path=registry_path,
        state_dir=resolved_state,
        dry_run=dry_run,
        backend_factory=backend_factory,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)

    raw_status = str(result.get("status") or "completed")
    if raw_status == "locked_skipped":
        return {
            "ok": True,
            "status": "locked",
            "message": "Another Hub sync is already running.",
            "project_filter": project_slug or None,
            "dry_run": dry_run,
            "duration_ms": elapsed_ms,
            "landed": 0,
            "skipped_delegated": 0,
            "not_modified_304": 0,
            "hubs": [],
            "quarantined_count": len(DispatchLedger(resolved_state).list_quarantined()),
        }

    ledger = DispatchLedger(resolved_state)
    hubs = result.get("hubs", [])
    if project_slug and isinstance(hubs, list):
        filtered_hubs = [
            h for h in hubs if not h.get("projects") or project_slug in h.get("projects", [])
        ]
    else:
        filtered_hubs = hubs

    landed_total = sum(int(h.get("landed") or 0) for h in filtered_hubs)
    delegated_total = sum(int(h.get("skipped_delegated") or 0) for h in filtered_hubs)
    not_modified_total = sum(
        1 for h in filtered_hubs if str(h.get("status") or "") == "not_modified_304"
    )
    error_hubs = [h for h in filtered_hubs if h.get("status") == "error"]
    if not dry_run:
        for h in error_hubs:
            err_msg = str(h.get("error") or "sync_error")
            for slug in h.get("projects", []):
                if isinstance(slug, str) and slug:
                    ledger.record_failure(slug, "sync-poll", err_msg)

    return {
        "ok": bool(result.get("ok", True)) and not error_hubs,
        "status": result.get("status", "completed"),
        "project_filter": project_slug or None,
        "dry_run": dry_run,
        "duration_ms": elapsed_ms,
        "landed": landed_total,
        "skipped_delegated": delegated_total,
        "not_modified_304": not_modified_total,
        "hubs": filtered_hubs,
        "quarantined_count": len(ledger.list_quarantined()),
    }


def render_plugin_schedule(
    interval: str,
    *,
    wake: str = "review",
    target: str = "antigravity-sidecar",
    registry_path: str | None = None,
    install: bool = False,
    config_dir: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Update the Auto-Handoff scheduler cadence without touching `config.json`."""
    if interval == "manual":
        return {
            "interval": "manual",
            "target": target,
            "installed": False,
            "notes": ["Manual polling selected; use 'Sync Now' in the dashboard to poll on demand."],
        }
    if interval not in POLL_INTERVAL_MINUTES:
        raise StateValidationError(
            f"Unsupported poll interval '{interval}'. Expected one of {sorted([*POLL_INTERVAL_MINUTES, 'manual'])}."
        )
    minutes = POLL_INTERVAL_MINUTES[interval]
    rendered = render_auto_handoff_schedule(
        target=target,
        wake=wake,
        interval_minutes=minutes,
        install=install,
        config_dir=config_dir,
        registry_path=registry_path,
        dry_run=dry_run,
    )
    rendered["interval"] = interval
    return rendered


def generate_detour_prompt(
    canonical_projects: dict[str, dict[str, Any]],
    *,
    project_slug: str,
    goal: str,
) -> dict[str, Any]:
    """Deterministically generate a 0-token Track B web-planner prompt for clipboard paste."""
    slug = validate_slug(project_slug)
    entry = canonical_projects.get(slug)
    if entry is None:
        raise StateValidationError(f"Project '{slug}' is not registered in projects.json.")
    clean_goal = " ".join(str(goal or "").split())
    if not clean_goal:
        raise StateValidationError("Goal description must not be empty.")
    if len(clean_goal) > 2000:
        clean_goal = clean_goal[:2000]

    project_name = str(entry.get("project") or slug)
    mode = str(entry.get("handoff_mode") or "1A-github")
    hub_repo = str(entry.get("hub_repo") or "<owner>/agy-handoff-hub")
    notebook_id = str(entry.get("notebook_id") or "").strip()

    notebook_note = (
        f"Ground claims in attached notebook `{notebook_id}` sources first."
        if notebook_id
        else "Attach the project's research notebook if additional sources are needed."
    )
    prompt = (
        f"Using ecosystem-planner for {project_name} (`{slug}`):\n\n"
        f"1. Read `projects/INDEX.md` and `projects/{slug}/snapshot.md` from private hub `{hub_repo}` ({mode}). "
        f"{notebook_note}\n"
        f"2. Plan this goal cleanly with Goal, Constraints/Risks, Ordered Steps, and Verification Gate:\n"
        f"   {clean_goal}\n"
        f"3. Save ONLY after I approve marking `status: approved` as "
        f"`projects/{slug}/inbox/<title-slug>-YYYYMMDD-HHMM.md` (zero secrets, zero banned model/vendor names in prose, <= 200 KiB)."
    )
    return {
        "project_slug": slug,
        "project": project_name,
        "handoff_mode": mode,
        "hub_repo": hub_repo,
        "notebook_id": notebook_id or None,
        "prompt": prompt,
    }


def read_job_log_chunk(
    state_dir: Path,
    job_id: str,
    *,
    byte_offset: int = 0,
    max_bytes: int = MAX_LOG_CHUNK_BYTES,
) -> dict[str, Any]:
    """Read a bounded <= 32 KiB log chunk from `${ECOSYSTEM_STATE_DIR}/logs/<job_id>.log`."""
    clean_id = str(job_id or "").strip()
    if not JOB_ID_RE.fullmatch(clean_id):
        raise StateValidationError(
            "Invalid job_id (expected 1-64 characters of [A-Za-z0-9._-])."
        )
    if byte_offset < 0:
        raise StateValidationError("byte_offset must be >= 0.")
    capped_max = min(max(int(max_bytes), 1), MAX_LOG_CHUNK_BYTES)
    logs_dir = (Path(state_dir) / "logs").resolve()
    raw_path = logs_dir / f"{clean_id}.log"
    if raw_path.is_symlink():
        raise StateValidationError("Refusing symlink log file.")
    log_path = raw_path.resolve()
    if not log_path.is_relative_to(logs_dir):
        raise StateValidationError("Refusing log path traversal.")
    if not log_path.is_file():
        return {
            "job_id": clean_id,
            "exists": False,
            "byte_offset": byte_offset,
            "next_offset": byte_offset,
            "total_bytes": 0,
            "eof": True,
            "chunk": "",
        }
    total_size = log_path.stat().st_size
    start = min(byte_offset, total_size)
    with open(log_path, "rb") as fh:
        fh.seek(start)
        raw = fh.read(capped_max)
    text = raw.decode("utf-8", errors="replace")
    next_offset = start + len(raw)
    return {
        "job_id": clean_id,
        "exists": True,
        "byte_offset": start,
        "next_offset": next_offset,
        "total_bytes": total_size,
        "eof": next_offset >= total_size,
        "chunk": text,
    }
