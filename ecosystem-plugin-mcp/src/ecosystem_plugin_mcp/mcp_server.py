"""FastMCP SEP-1865 stdio server for the Google Ecosystem native Antigravity plugin."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from .poller import (
    generate_detour_prompt,
    list_local_handoff_notes,
    load_canonical_projects,
    read_job_log_chunk,
    read_last_poll_summary,
    render_plugin_schedule,
    sync_now,
)
from .state import (
    DispatchLedger,
    PluginConfigStore,
    MutationApprovalStore,
    StateConflictError,
    StateValidationError,
    UiPrefsStore,
    append_audit_jsonl,
    resolve_plugin_data_dir,
    resolve_state_dir,
    utc_iso_now,
    validate_slug,
)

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
        exec_mode = cfg["project_modes"].get(slug, "review")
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

    clean_filter = validate_slug(project_slug) if project_slug else ""
    filtered_notes = (
        [n for n in notes if n["project_slug"] == clean_filter] if clean_filter else notes
    )

    snapshot: dict[str, Any] = {
        "generated_at": utc_iso_now(),
        "milestone": "v2.0-alpha1 (M1)",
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
        "deep_research": {
            "enabled": False,
            "milestone_note": "Track B detour prompt generator is live; Track A async Deep Research unlocks in M2.",
            **cfg["deep_research"],
        },
        "mode3_status": {
            "worktree_runner_ready": False,
            "milestone_note": "Per-project preference & safety hooks active; isolated worktree Draft-PR runner lands in M3.",
        },
        "jobs": [],
    }
    if include_logs:
        snapshot["poll_status"]["recent"] = poll_tail["recent"]
    return snapshot


def create_server(
    *,
    registry_path: str | None = None,
    state_dir: str | Path | None = None,
    plugin_data_dir: str | Path | None = None,
    app_html_path: str | Path | None = None,
    sync_runner: Any = None,
) -> FastMCP:
    """Create the 8-tool (`1` model-visible + `7` APP_ONLY) FastMCP plugin server."""
    resolved_state = resolve_state_dir(state_dir)
    resolved_plugin_data = resolve_plugin_data_dir(plugin_data_dir)
    approvals = MutationApprovalStore(ttl_seconds=300)
    sync_impl = sync_runner or sync_now

    html_override = Path(app_html_path).expanduser().resolve() if app_html_path else DEFAULT_STATIC_HTML

    mcp = FastMCP(
        name="google-ecosystem-plugin",
        instructions=(
            "Google Ecosystem native Antigravity Plugin. Use `open_ecosystem_dashboard` to open or update "
            "the interactive Google Ecosystem dashboard in the side pane or sidebar."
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
            "polling cadence, Track B prompts, and Mode 2/3 switches)."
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
            f"Google Ecosystem dashboard ready: {len(snapshot['projects'])} project(s), "
            f"{len(snapshot['inbox_notes'])} note(s), poll={snapshot['poll_interval']}."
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
        description="Validate a dashboard setting change and mint a 300s CAS approval token.",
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
            normalized = {"interval": interval}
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
        elif action in {"approve_and_build", "start_deep_research", "refresh_merged_snapshot"}:
            raise StateValidationError(
                f"Action '{action}' is scheduled for a later milestone (M2 Track A / M3 Mode 3 runner)."
            )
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
        description="Execute a previously previewed dashboard mutation with strict CAS verification.",
        meta=APP_ONLY_META,
    )
    def app_confirm_mutation(
        approval_id: str,
        expected_revision: int | None = None,
        expected_projects_sha256: str | None = None,
    ) -> dict[str, Any]:
        cfg_store = PluginConfigStore(resolved_state)
        current_cfg = cfg_store.load()
        _, reg_sha, _ = load_canonical_projects(registry_path)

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
            sched_preview = render_plugin_schedule(
                payload["interval"], registry_path=registry_path, install=False, dry_run=True
            )
            result["state_revision"] = updated["state_revision"]
            result["poll_interval"] = updated["poll_interval"]
            result["schedule_note"] = (sched_preview.get("notes") or [""])[0]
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

        append_audit_jsonl(
            resolved_state,
            {
                "action": f"mutation:{action}",
                "payload": payload,
                "result": result,
            },
        )
        return result

    @mcp.tool(
        name="app_generate_detour_prompt",
        title="Generate Web-Planner Prompt",
        description="Deterministically build a Track B web-planner prompt for clipboard copy.",
        meta=APP_ONLY_META,
    )
    def app_generate_detour_prompt(project_slug: str, goal: str) -> dict[str, Any]:
        _, _, canonical = load_canonical_projects(registry_path)
        return generate_detour_prompt(canonical, project_slug=project_slug, goal=goal)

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
    parser.add_argument("--app-html", default=None, help="Override dashboard.html bundle path.")
    args = parser.parse_args(argv)

    server = create_server(
        registry_path=args.registry,
        state_dir=args.state_dir,
        plugin_data_dir=args.data_dir,
        app_html_path=args.app_html,
    )
    server.run(transport="stdio", show_banner=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
