"""FastMCP SEP-1865 stdio server for the Google Ecosystem native Antigravity plugin (v2.0.0)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from .helper_bridge import draft_post_merge_snapshot, triage_rough_note
from .memory_router import (
    MemoryIndexStore,
    build_smart_track_b_prompts,
)
from .poller import (
    _project_handoff_dir,
    generate_detour_prompt,
    list_local_handoff_notes,
    load_canonical_projects,
    read_job_log_chunk,
    read_last_poll_summary,
    render_plugin_schedule,
    sync_now,
)
from .research_bridge import (
    ACTIVE_INTERACTION_STATUSES,
    ResearchJobStore,
    cancel_research_job,
    poll_research_job,
    start_research_job,
)
from .state import (
    DispatchLedger,
    MutationApprovalStore,
    PluginConfigStore,
    StateConflictError,
    StateValidationError,
    UiPrefsStore,
    append_audit_jsonl,
    resolve_plugin_data_dir,
    resolve_state_dir,
    utc_iso_now,
    validate_slug,
)
from .worktree_runner import BuildJobStore, refresh_merged_prs, run_mode3_build

UI_RESOURCE_URI = "ui://google-ecosystem/dashboard.html"
OPEN_DASHBOARD_META: dict[str, Any] = {
    "ui": {"resourceUri": UI_RESOURCE_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Google Ecosystem"},
            {"type": "global", "title": "Ecosystem Command Center"},
        ]
    },
}
APP_ONLY_META: dict[str, Any] = {"ui": {"visibility": ["app"]}}
DEFAULT_STATIC_HTML = Path(__file__).resolve().parent / "static" / "dashboard.html"


def _summarize_helper(cfg: dict[str, Any]) -> dict[str, Any]:
    helper = dict(cfg.get("small_helper") or {})
    cred_env = str(helper.get("credential_env") or "")
    cred_present = bool(cred_env and os.environ.get(cred_env, "").strip())
    return {
        "mode": str(helper.get("mode") or "off"),
        "provider": str(helper.get("provider") or "openai_compatible"),
        "endpoint": str(helper.get("endpoint") or ""),
        "model_id": str(helper.get("model_id") or ""),
        "credential_env": cred_env,
        "credential_present": cred_present,
        "max_output_tokens": int(helper.get("max_output_tokens") or 512),
        "timeout_seconds": int(helper.get("timeout_seconds") or 20),
    }


def _summarize_memory_router(cfg: dict[str, Any], state_dir: Path) -> dict[str, Any]:
    mr = cfg.get("memory_router") if isinstance(cfg.get("memory_router"), dict) else {}
    cred_env = str(mr.get("credential_env") or "GEMINI_API_KEY")
    cred_present = bool(cred_env and os.environ.get(cred_env, "").strip())
    idx_stats = MemoryIndexStore(state_dir).stats()
    return {
        "mode": str(mr.get("mode") or "off"),
        "embedding_provider": str(mr.get("embedding_provider") or "gemini"),
        "embedding_model": str(mr.get("embedding_model") or "gemini-embedding-2"),
        "embedding_dim": int(mr.get("embedding_dim") or 768),
        "embedding_endpoint": str(mr.get("embedding_endpoint") or ""),
        "decision_model": str(mr.get("decision_model") or "gemini-decision-1"),
        "credential_env": cred_env,
        "credential_present": cred_present,
        "indexed_docs": int(idx_stats.get("indexed_docs") or 0),
        "embedded_docs": int(idx_stats.get("embedded_docs") or 0),
        "indexed_at": idx_stats.get("indexed_at"),
    }


def _validate_plan_path_for_project(plan_path_raw: str, entry: dict[str, Any]) -> Path:
    """Verify a plan_path is a real regular .md file inside the project's configured handoff directory."""
    raw = str(plan_path_raw or "").strip()
    if not raw:
        raise StateValidationError("plan_path must not be empty.")
    candidate = Path(raw).expanduser()
    if candidate.is_symlink():
        raise StateValidationError("Refusing symlink plan_path.")
    resolved = candidate.resolve()
    if not resolved.is_file() or resolved.suffix.lower() != ".md":
        raise StateValidationError(f"Plan file does not exist or is not Markdown: '{raw}'.")
    handoff_dir = _project_handoff_dir(entry)
    if handoff_dir is None or not resolved.is_relative_to(handoff_dir.resolve()):
        raise StateValidationError("Refusing plan_path outside project's registered handoff directory.")
    return resolved


def _detect_existing_sidecar_wake(sidecar_file: Path) -> str:
    """Preserve an existing sidecar's `--wake` mode (fail safe to 'none' if absent/unreadable)."""
    if not sidecar_file.is_file():
        return "none"
    try:
        data = json.loads(sidecar_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "none"
    args = data.get("args") if isinstance(data, dict) else None
    if isinstance(args, list):
        for idx, item in enumerate(args):
            if str(item) == "--wake" and idx + 1 < len(args):
                val = str(args[idx + 1]).strip()
                if val in {"none", "review"}:
                    return val
            if isinstance(item, str) and item.startswith("--wake="):
                val = item.split("=", 1)[1].strip()
                if val in {"none", "review"}:
                    return val
    return "none"


def _build_state_snapshot(
    *,
    registry_path: str | None,
    state_dir: Path,
    plugin_data_dir: Path,
    project_slug: str = "",
    include_logs: bool = False,
) -> dict[str, Any]:
    cfg_store = PluginConfigStore(state_dir)
    cfg = cfg_store.load()
    reg_file, reg_sha, canonical = load_canonical_projects(registry_path)
    notes = list_local_handoff_notes(canonical)
    ledger = DispatchLedger(state_dir)
    quarantined = ledger.list_quarantined()
    poll_tail = read_last_poll_summary(state_dir)
    ui_prefs = UiPrefsStore(plugin_data_dir).load()

    research_store = ResearchJobStore(state_dir)
    build_store = BuildJobStore(state_dir)

    clean_filter = validate_slug(project_slug) if project_slug else ""
    research_jobs = research_store.list_jobs(project_slug=clean_filter)[:20]
    build_jobs = build_store.list_jobs(project_slug=clean_filter)[:20]

    notes_by_slug: dict[str, list[dict[str, Any]]] = {}
    for note in notes:
        notes_by_slug.setdefault(note["project_slug"], []).append(note)

    quarantined_by_slug: dict[str, list[dict[str, Any]]] = {}
    for q in quarantined:
        quarantined_by_slug.setdefault(str(q.get("project_slug") or ""), []).append(q)

    projects_list: list[dict[str, Any]] = []
    for slug, entry in canonical.items():
        proj_notes = notes_by_slug.get(slug, [])
        q_items = quarantined_by_slug.get(slug, [])
        exec_mode = cfg["project_modes"].get(
            slug, str(entry.get("execution_mode") or "review")
        )
        projects_list.append(
            {
                "slug": slug,
                "project": str(entry.get("project") or slug),
                "tag": str(entry.get("tag") or ""),
                "repo": str(entry.get("repo") or ""),
                "handoff_mode": str(entry.get("handoff_mode") or "1B"),
                "hub_repo": str(entry.get("hub_repo") or ""),
                "obsidian_enabled": entry.get("obsidian_enabled", True) is not False,
                "notebook_id": str(entry.get("notebook_id") or ""),
                "execution_mode": exec_mode,
                "pending_notes_count": sum(1 for n in proj_notes if n.get("status") == "approved"),
                "total_notes_count": len(proj_notes),
                "quarantined_count": len(q_items),
            }
        )

    filtered_notes = (
        [n for n in notes if n["project_slug"] == clean_filter] if clean_filter else notes
    )

    research_cred_env = str(cfg["deep_research"].get("credential_env") or "ECOSYSTEM_RESEARCH_KEY")
    research_key_ready = bool(os.environ.get(research_cred_env, "").strip())

    active_tail_jobs = [
        {"job_id": j["job_id"], "status": j["status"], "project_slug": j["project_slug"]}
        for j in build_jobs
        if j.get("status") in {"running", "queued"}
    ] + [
        {"job_id": j["job_id"], "status": j["status"], "project_slug": j["project_slug"]}
        for j in research_jobs
        if j.get("status") in ACTIVE_INTERACTION_STATUSES
    ]

    snapshot: dict[str, Any] = {
        "generated_at": utc_iso_now(),
        "milestone": "v2.1.0",
        "state_dir": str(state_dir),
        "registry_path": reg_file,
        "state_revision": int(cfg["state_revision"]),
        "projects_json_sha256": reg_sha,
        "poll_interval": str(cfg["poll_interval"]),
        "selected_project": clean_filter or ui_prefs.get("selected_project") or "",
        "active_tab": ui_prefs.get("active_tab") or "projects",
        "projects": projects_list,
        "inbox_notes": filtered_notes[:40],
        "quarantined": quarantined,
        "poll_status": {
            "interval": str(cfg["poll_interval"]),
            "last_event_ts": poll_tail["last_event_ts"],
            "total_events": poll_tail["total_events"],
        },
        "small_helper": _summarize_helper(cfg),
        "memory_router": _summarize_memory_router(cfg, state_dir),
        "deep_research": {
            "enabled": research_key_ready,
            "daily_count": research_store.count_today(),
            "milestone_note": (
                f"Track A ready ({research_cred_env} detected); Track B prompt generator is always 0 tokens."
                if research_key_ready
                else f"Set env var {research_cred_env} to run Track A Deep Research; Track B works at 0 tokens."
            ),
            **cfg["deep_research"],
        },
        "research_jobs": research_jobs,
        "mode3_status": {
            "worktree_runner_ready": True,
            "milestone_note": "Mode 3 builds run inside isolated git worktrees -> 4-check gate -> Draft PR only.",
        },
        "builds": build_jobs,
        "jobs": active_tail_jobs,
    }
    if include_logs:
        snapshot["poll_status"]["recent"] = poll_tail["recent"]
    return snapshot


def create_server(
    *,
    registry_path: str | None = None,
    state_dir: str | Path | None = None,
    plugin_data_dir: str | Path | None = None,
    sidecar_config_dir: str | Path | None = None,
    app_html_path: str | Path | None = None,
    sync_runner: Any = None,
    research_client_factory: Any = None,
    build_runner: Any = None,
    pr_viewer: Any = None,
    hub_backend_factory: Any = None,
    helper_http_client: Any = None,
    embedding_client_factory: Any = None,
    decision_client_factory: Any = None,
) -> FastMCP:
    """Create the 8-tool (`1` model-visible + `7` APP_ONLY) FastMCP plugin server."""
    resolved_state = resolve_state_dir(state_dir)
    resolved_plugin_data = resolve_plugin_data_dir(plugin_data_dir)
    env_sidecar_cfg = os.environ.get("ECOSYSTEM_SIDECAR_CONFIG_DIR", "").strip()
    resolved_sidecar_cfg = (
        Path(sidecar_config_dir).expanduser().resolve()
        if sidecar_config_dir is not None
        else (
            Path(env_sidecar_cfg).expanduser().resolve()
            if env_sidecar_cfg
            else (Path.home() / ".gemini" / "config").resolve()
        )
    )
    approvals = MutationApprovalStore(ttl_seconds=300)
    sync_impl = sync_runner or sync_now
    build_impl = build_runner or run_mode3_build

    html_override = Path(app_html_path).expanduser().resolve() if app_html_path else DEFAULT_STATIC_HTML

    mcp = FastMCP(
        name="google-ecosystem-plugin",
        instructions=(
            "Google Ecosystem native Antigravity Plugin (v2.0.0). Use `open_ecosystem_dashboard` to open "
            "or update the interactive Google Ecosystem dashboard in the side pane or sidebar."
        ),
    )

    @mcp.resource(
        UI_RESOURCE_URI,
        name="Google Ecosystem Dashboard",
        mime_type="text/html;profile=mcp-app",
        meta={"ui": {"prefersBorder": False}},
    )
    def dashboard_html() -> str:
        env_raw = os.environ.get("ECOSYSTEM_APP_HTML", "").strip()
        if env_raw:
            candidate = Path(env_raw).expanduser()
            if not candidate.is_symlink() and candidate.is_file():
                resolved = candidate.resolve()
                if resolved.suffix.lower() in {".html", ".htm"}:
                    return resolved.read_text(encoding="utf-8")
        if html_override.is_file() and not html_override.is_symlink():
            return html_override.read_text(encoding="utf-8")
        return "<!doctype html><html><body><p>Google Ecosystem UI bundle not built yet.</p></body></html>"

    @mcp.tool(
        name="open_ecosystem_dashboard",
        title="Google Ecosystem",
        description=(
            "Open the interactive Google Ecosystem dashboard (projects, Hub inbox plans, "
            "polling cadence, Track A/B research, Mode 3 Draft PRs, and optional small helper)."
        ),
        meta=OPEN_DASHBOARD_META,
    )
    def open_ecosystem_dashboard(project_slug: str = "", tab: str = "projects") -> ToolResult:
        clean_tab = tab if tab in {"projects", "inbox", "research", "builds", "settings"} else "projects"
        clean_slug = validate_slug(project_slug) if project_slug.strip() else ""
        snapshot = _build_state_snapshot(
            registry_path=registry_path,
            state_dir=resolved_state,
            plugin_data_dir=resolved_plugin_data,
            project_slug=clean_slug,
        )
        snapshot["active_tab"] = clean_tab
        summary = (
            f"Google Ecosystem v2.0 dashboard ready: {len(snapshot['projects'])} project(s), "
            f"{len(snapshot['inbox_notes'])} note(s), {len(snapshot['builds'])} build(s), "
            f"poll={snapshot['poll_interval']}."
        )
        return ToolResult(
            content=[TextContent(type="text", text=summary[:500])],
            structured_content=snapshot,
        )

    @mcp.tool(
        name="app_get_state",
        title="Get Dashboard State",
        description="Read full plugin dashboard state for UI rendering.",
        meta=APP_ONLY_META,
    )
    def app_get_state(project_slug: str = "", include_logs: bool = False) -> dict[str, Any]:
        clean_slug = validate_slug(project_slug) if project_slug.strip() else ""
        return _build_state_snapshot(
            registry_path=registry_path,
            state_dir=resolved_state,
            plugin_data_dir=resolved_plugin_data,
            project_slug=clean_slug,
            include_logs=include_logs,
        )

    @mcp.tool(
        name="app_sync_now",
        title="Sync Hub Now",
        description="Trigger an immediate 0-token dual-ETag Hub poll.",
        meta=APP_ONLY_META,
    )
    def app_sync_now(project_slug: str = "") -> dict[str, Any]:
        result = sync_impl(
            registry_path=registry_path,
            state_dir=resolved_state,
            project_slug=project_slug.strip(),
        )
        append_audit_jsonl(
            resolved_state,
            {
                "action": "app_sync_now",
                "project_slug": project_slug.strip() or None,
                "status": result.get("status"),
                "landed": result.get("landed"),
                "not_modified_304": result.get("not_modified_304"),
            },
        )
        return result

    @mcp.tool(
        name="app_preview_mutation",
        title="Preview Dashboard Mutation",
        description="Validate a dashboard action and mint a 300s single-use CAS approval token.",
        meta=APP_ONLY_META,
    )
    def app_preview_mutation(action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = dict(payload or {})
        cfg = PluginConfigStore(resolved_state).load()
        _, reg_sha, canonical = load_canonical_projects(registry_path)

        if action == "set_poll_interval":
            interval = str(body.get("interval") or "").strip()
            if interval not in {"1m", "5m", "15m", "manual"}:
                raise StateValidationError("interval must be one of: 1m, 5m, 15m, manual.")
            summary = f"Change Hub polling interval from '{cfg['poll_interval']}' to '{interval}'."
            normalized: dict[str, Any] = {"interval": interval}
        elif action == "set_project_mode":
            slug = validate_slug(str(body.get("project_slug") or ""))
            if slug not in canonical:
                raise StateValidationError(f"Unknown project_slug '{slug}'.")
            mode = str(body.get("execution_mode") or "").strip()
            if mode not in {"review", "auto_branch"}:
                raise StateValidationError("execution_mode must be 'review' or 'auto_branch'.")
            summary = f"Set execution mode for '{slug}' to '{mode}'."
            normalized = {"project_slug": slug, "execution_mode": mode}
        elif action == "reset_quarantine":
            slug = validate_slug(str(body.get("project_slug") or ""))
            plan_sha = str(body.get("plan_sha256") or "").strip() or None
            summary = f"Clear 3-strike quarantine ledger for '{slug}'."
            normalized = {"project_slug": slug, "plan_sha256": plan_sha}
        elif action == "configure_helper":
            normalized = PluginConfigStore.normalize_helper_config(
                mode=str(body.get("mode") or "off").strip(),
                provider=str(body.get("provider") or "openai_compatible").strip(),
                endpoint=str(body.get("endpoint") or "").strip(),
                model_id=str(body.get("model_id") or "").strip(),
                credential_env=str(body.get("credential_env") or "").strip(),
                max_output_tokens=body.get("max_output_tokens", 512),
                timeout_seconds=body.get("timeout_seconds", 20),
            )
            summary = (
                f"Update optional small helper config (mode={normalized['mode']}, "
                f"provider={normalized['provider']}, model={normalized['model_id'] or 'unset'})."
            )
        elif action == "start_deep_research":
            slug = validate_slug(str(body.get("project_slug") or ""))
            if slug not in canonical:
                raise StateValidationError(f"Unknown project_slug '{slug}'.")
            goal = " ".join(str(body.get("goal") or "").split())
            if not goal:
                raise StateValidationError("Research goal must not be empty.")
            summary = f"Launch Track A async Deep Research for '{slug}': {goal[:90]}"
            normalized = {"project_slug": slug, "goal": goal[:1000]}
        elif action in {"poll_deep_research", "cancel_deep_research"}:
            job_id = str(body.get("job_id") or "").strip()
            if not job_id or ResearchJobStore(resolved_state).get(job_id) is None:
                raise StateValidationError(f"Unknown research job_id '{job_id}'.")
            verb = "Poll" if action == "poll_deep_research" else "Cancel"
            summary = f"{verb} Track A Deep Research job '{job_id}'."
            normalized = {"job_id": job_id}
        elif action == "approve_and_build":
            slug = validate_slug(str(body.get("project_slug") or ""))
            entry = canonical.get(slug)
            if entry is None:
                raise StateValidationError(f"Unknown project_slug '{slug}'.")
            plan_path = _validate_plan_path_for_project(str(body.get("plan_path") or ""), entry)
            push_and_pr = bool(body.get("push_and_pr", True))
            summary = (
                f"Run isolated Mode 3 worktree build for '{slug}' from '{plan_path.name}' "
                + ("-> 4-check gate -> Draft PR." if push_and_pr else "-> local verification only.")
            )
            normalized = {
                "project_slug": slug,
                "plan_path": str(plan_path),
                "push_and_pr": push_and_pr,
            }
        elif action == "refresh_merged_snapshot":
            summary = "Check open Mode 3 Draft PRs and refresh Hub snapshot.md for MERGED PRs only."
            normalized = {}
        elif action == "triage_rough_note":
            note_text = str(body.get("text") or "").strip()
            if not note_text:
                raise StateValidationError("Rough note text must not be empty.")
            summary = f"Triage rough note ({len(note_text)} chars) using small helper ({cfg['small_helper']['mode']})."
            normalized = {"text": note_text[:4000]}
        elif action == "configure_memory_router":
            normalized = PluginConfigStore.normalize_memory_router_config(
                mode=str(body.get("mode") or "off").strip(),
                embedding_provider=str(body.get("embedding_provider") or "gemini").strip(),
                embedding_model=str(body.get("embedding_model") or "gemini-embedding-2").strip(),
                embedding_dim=body.get("embedding_dim", 768),
                embedding_endpoint=str(body.get("embedding_endpoint") or "").strip(),
                decision_model=str(body.get("decision_model") or "gemini-decision-1").strip(),
                credential_env=str(body.get("credential_env") or "GEMINI_API_KEY").strip(),
            )
            summary = (
                f"Update Memory & Decision Router (mode={normalized['mode']}, "
                f"embed={normalized['embedding_model']}@{normalized['embedding_dim']}d, "
                f"decision={normalized['decision_model']})."
            )
        elif action == "reindex_memory":
            mr_cfg = cfg["memory_router"]
            summary = (
                f"Reindex cross-project Markdown memory across {len(canonical)} project(s) "
                f"(mode={mr_cfg['mode']}, model={mr_cfg['embedding_model']})."
            )
            normalized = {}
        else:
            raise StateValidationError(f"Unsupported mutation action '{action}'.")

        return approvals.create_preview(
            action=action,
            payload=normalized,
            state_revision=int(cfg["state_revision"]),
            projects_json_sha256=reg_sha,
            summary=summary,
        )

    @mcp.tool(
        name="app_confirm_mutation",
        title="Confirm Dashboard Mutation",
        description="Execute a previously previewed dashboard action with strict CAS verification.",
        meta=APP_ONLY_META,
    )
    def app_confirm_mutation(
        approval_id: str,
        expected_revision: int | None = None,
        expected_projects_sha256: str | None = None,
    ) -> dict[str, Any]:
        cfg_store = PluginConfigStore(resolved_state)
        current_cfg = cfg_store.load()
        _, reg_sha, canonical = load_canonical_projects(registry_path)

        rec = approvals.consume(
            approval_id,
            current_revision=int(current_cfg["state_revision"]),
            current_projects_sha256=reg_sha,
            expected_revision=expected_revision,
            expected_projects_sha256=expected_projects_sha256,
        )
        action = rec["action"]
        payload = rec["payload"]
        result: dict[str, Any] = {"ok": True, "action": action}

        if action == "set_poll_interval":
            updated = cfg_store.set_poll_interval(
                payload["interval"], expected_revision=int(current_cfg["state_revision"])
            )
            sidecar_file = resolved_sidecar_cfg / "sidecars" / "hub-watcher" / "sidecar.json"
            existing_wake = _detect_existing_sidecar_wake(sidecar_file)
            should_sync_sidecar = sidecar_file.is_file() and payload["interval"] != "manual"
            sched = render_plugin_schedule(
                payload["interval"],
                wake=existing_wake,
                registry_path=registry_path,
                config_dir=resolved_sidecar_cfg,
                install=should_sync_sidecar,
                dry_run=not should_sync_sidecar,
            )
            result["state_revision"] = updated["state_revision"]
            result["poll_interval"] = updated["poll_interval"]
            result["sidecar_updated"] = bool(sched.get("installed", False))
            result["sidecar_wake"] = existing_wake
            result["schedule_note"] = (sched.get("notes") or [""])[0]
        elif action == "set_project_mode":
            updated = cfg_store.set_project_mode(
                payload["project_slug"],
                payload["execution_mode"],
                expected_revision=int(current_cfg["state_revision"]),
            )
            result["state_revision"] = updated["state_revision"]
            result["project_slug"] = payload["project_slug"]
            result["execution_mode"] = payload["execution_mode"]
        elif action == "reset_quarantine":
            cleared = DispatchLedger(resolved_state).reset_quarantine(
                payload["project_slug"], payload.get("plan_sha256")
            )
            result["state_revision"] = int(current_cfg["state_revision"])
            result["cleared"] = cleared
        elif action == "configure_helper":
            updated = cfg_store.configure_helper(
                mode=payload["mode"],
                provider=payload["provider"],
                endpoint=payload["endpoint"],
                model_id=payload["model_id"],
                credential_env=payload["credential_env"],
                max_output_tokens=payload["max_output_tokens"],
                timeout_seconds=payload["timeout_seconds"],
                expected_revision=int(current_cfg["state_revision"]),
            )
            result["state_revision"] = updated["state_revision"]
            result["small_helper"] = _summarize_helper(updated)
        elif action == "start_deep_research":
            client = research_client_factory() if research_client_factory else None
            job = start_research_job(
                state_dir=resolved_state,
                canonical_projects=canonical,
                deep_research_cfg=current_cfg["deep_research"],
                project_slug=payload["project_slug"],
                goal=payload["goal"],
                client=client,
            )
            result["job"] = job
        elif action == "poll_deep_research":
            client = research_client_factory() if research_client_factory else None
            job = poll_research_job(
                state_dir=resolved_state,
                canonical_projects=canonical,
                deep_research_cfg=current_cfg["deep_research"],
                job_id=payload["job_id"],
                client=client,
                hub_backend_factory=hub_backend_factory,
            )
            result["job"] = job
        elif action == "cancel_deep_research":
            client = research_client_factory() if research_client_factory else None
            job = cancel_research_job(
                state_dir=resolved_state,
                deep_research_cfg=current_cfg["deep_research"],
                job_id=payload["job_id"],
                client=client,
            )
            result["job"] = job
        elif action == "approve_and_build":
            slug = payload["project_slug"]
            entry = canonical.get(slug)
            if entry is None:
                raise StateConflictError(f"Project '{slug}' removed before build confirmation.")
            job = build_impl(
                state_dir=resolved_state,
                project_slug=slug,
                project_entry=entry,
                plan_path=payload["plan_path"],
                push_and_pr=payload.get("push_and_pr", True),
            )
            result["build"] = job
        elif action == "refresh_merged_snapshot":
            helper_cfg = current_cfg["small_helper"]

            def _drafter(
                *, project_name: str, merge_sha: str, pr_title: str, changed_files: list[str]
            ) -> str:
                return draft_post_merge_snapshot(
                    project_name=project_name,
                    merge_sha=merge_sha,
                    pr_title=pr_title,
                    changed_files=changed_files,
                    helper_cfg=helper_cfg,
                    http_client=helper_http_client,
                )

            refreshed = refresh_merged_prs(
                state_dir=resolved_state,
                canonical_projects=canonical,
                pr_viewer=pr_viewer,
                snapshot_drafter=_drafter,
                hub_backend_factory=hub_backend_factory,
            )
            result["refresh"] = refreshed
        elif action == "triage_rough_note":
            triaged = triage_rough_note(
                payload["text"],
                canonical,
                current_cfg["small_helper"],
                http_client=helper_http_client,
            )
            result["triage"] = triaged
        elif action == "configure_memory_router":
            updated = cfg_store.configure_memory_router(
                mode=payload["mode"],
                embedding_provider=payload["embedding_provider"],
                embedding_model=payload["embedding_model"],
                embedding_dim=payload["embedding_dim"],
                embedding_endpoint=payload["embedding_endpoint"],
                decision_model=payload["decision_model"],
                credential_env=payload["credential_env"],
                expected_revision=int(current_cfg["state_revision"]),
            )
            result["state_revision"] = updated["state_revision"]
            result["memory_router"] = _summarize_memory_router(updated, resolved_state)
        elif action == "reindex_memory":
            emb_client = embedding_client_factory() if embedding_client_factory else None
            reindex_res = MemoryIndexStore(resolved_state).reindex(
                canonical,
                current_cfg["memory_router"],
                embedding_client=emb_client,
            )
            result["reindex"] = reindex_res

        append_audit_jsonl(
            resolved_state,
            {
                "action": f"mutation:{action}",
                "payload": payload if action != "triage_rough_note" else {"chars": len(payload.get("text", ""))},
                "ok": True,
            },
        )
        return result

    @mcp.tool(
        name="app_generate_detour_prompt",
        title="Generate Smart Track B Prompts",
        description="Build both Track B prompts (Notebook Search <= 900 chars + Web App Plan) with cross-project memory and optional gemini-decision-1 routing.",
        meta=APP_ONLY_META,
    )
    def app_generate_detour_prompt(project_slug: str = "", goal: str = "") -> dict[str, Any]:
        _, _, canonical = load_canonical_projects(registry_path)
        cfg = PluginConfigStore(resolved_state).load()
        emb_client = embedding_client_factory() if embedding_client_factory else None
        dec_client = decision_client_factory() if decision_client_factory else None
        return build_smart_track_b_prompts(
            state_dir=resolved_state,
            canonical_projects=canonical,
            memory_cfg=cfg["memory_router"],
            project_slug=project_slug,
            goal=goal,
            embedding_client=emb_client,
            decision_client=dec_client,
        )

    @mcp.tool(
        name="app_save_ui_prefs",
        title="Save UI View Preferences",
        description="Persist selected tab and project in plugin-private ui-state.json.",
        meta=APP_ONLY_META,
    )
    def app_save_ui_prefs(active_tab: str, selected_project: str = "") -> dict[str, Any]:
        return UiPrefsStore(resolved_plugin_data).save(
            active_tab=active_tab, selected_project=selected_project
        )

    @mcp.tool(
        name="app_tail_job_log",
        title="Tail Job Log",
        description="Read a bounded <= 32 KiB slice of a job log.",
        meta=APP_ONLY_META,
    )
    def app_tail_job_log(job_id: str, byte_offset: int = 0) -> dict[str, Any]:
        return read_job_log_chunk(resolved_state, job_id, byte_offset=byte_offset)

    return mcp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ecosystem-plugin-mcp",
        description="Run the Google Ecosystem native Antigravity MCP App server over stdio.",
    )
    parser.add_argument("--data-dir", default=None, help="Override plugin-private UI data dir (${PLUGIN_DATA}).")
    parser.add_argument("--state-dir", default=None, help="Override shared state dir (~/.config/google-ecosystem/state).")
    parser.add_argument("--registry", default=None, help="Override projects.json path.")
    parser.add_argument("--sidecar-config-dir", default=None, help="Override ~/.gemini/config dir for sidecar updates.")
    parser.add_argument("--app-html", default=None, help="Override dashboard.html bundle path.")
    args = parser.parse_args(argv)

    server = create_server(
        registry_path=args.registry,
        state_dir=args.state_dir,
        plugin_data_dir=args.data_dir,
        sidecar_config_dir=args.sidecar_config_dir,
        app_html_path=args.app_html,
    )
    server.run(transport="stdio", show_banner=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
