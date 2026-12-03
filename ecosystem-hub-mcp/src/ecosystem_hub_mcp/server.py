"""FastMCP StreamableHTTP server exposing the bounded 9-tool Unified Hub surface."""

from __future__ import annotations

import os
from typing import Any, Literal

from fastmcp import FastMCP
from fastmcp.server.auth import AuthProvider
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
import uvicorn

from .auth import AllowedEmailMiddleware, build_google_auth, check_allowed_email
from .linter import (
    LintError,
    STALE_SNAPSHOT_HOURS,
    compute_age_hours,
    ensure_frontmatter,
    ensure_inbox_frontmatter,
    make_inbox_filename,
    parse_frontmatter_fields,
    slugify_segment,
    validate_content,
    validate_filename,
    validate_inbox_filename,
)
from .storage import GCSBackend, LocalFilesystemBackend, StorageBackend

DEFAULT_HANDOFF_DIR = os.path.join(
    os.path.expanduser("~"), "Documents", "Obsidian Vault", "_Handoff"
)

HUB_INSTRUCTIONS = (
    "Unified Hub MCP for project planning (strictly 9 tools, zero deletes). "
    "1) Start project chats by calling list_projects() and read_project_context(project, include_runs=5); "
    "warn the user if is_stale is true (>7 days old). "
    "2) Use plain project names with save_project_plan / read_project_plan / archive_project_plan "
    "(never invent 2-5 letter Obsidian tags). "
    "3) Save iterative drafts with status='draft'; set status='approved' ONLY after explicit user approval. "
    "4) Never include API keys, tokens, secrets, or AI vendor/model names in prose (use role names like "
    "'the planner' or 'the builder'; URLs inside markdown links are allowed). "
    "5) After saving an approved plan, tell the user to ask Antigravity to run handoff-sync."
)


def build_backend() -> StorageBackend:
    """Select GCS backend when HANDOFF_GCS_BUCKET is set, otherwise local _Handoff/."""
    bucket = os.environ.get("HANDOFF_GCS_BUCKET", "").strip()
    if bucket:
        prefix = os.environ.get("HANDOFF_GCS_PREFIX", "_Handoff").strip() or "_Handoff"
        inbox_prefix = os.environ.get("HANDOFF_GCS_INBOX_PREFIX", "_Inbox").strip() or "_Inbox"
        snapshots_prefix = os.environ.get("HANDOFF_GCS_SNAPSHOTS_PREFIX", "_Snapshots").strip() or "_Snapshots"
        runs_prefix = os.environ.get("HANDOFF_GCS_RUNS_PREFIX", "_Runs").strip() or "_Runs"
        return GCSBackend(
            bucket_name=bucket,
            prefix=prefix,
            inbox_prefix=inbox_prefix,
            snapshots_prefix=snapshots_prefix,
            runs_prefix=runs_prefix,
        )
    handoff_dir = os.environ.get("HANDOFF_DIR", DEFAULT_HANDOFF_DIR)
    return LocalFilesystemBackend(handoff_dir)


def create_server(
    backend: StorageBackend | None = None,
    auth: AuthProvider | None = None,
    allowed_email: str | None = None,
) -> FastMCP:
    """Create the scoped 9-tool FastMCP server instance (4 v1 + 5 v2 Hub tools)."""
    store = backend or build_backend()
    mcp = FastMCP("ecosystem-hub-mcp", instructions=HUB_INSTRUCTIONS, auth=auth)

    def _authorize() -> None:
        if auth is not None:
            check_allowed_email(allowed_email)

    @mcp.custom_route("/health", methods=["GET"])
    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "backend": store.backend_name,
                "auth_mode": "google" if auth is not None else "none",
            }
        )

    @mcp.tool()
    def list_handoff_notes(tag: str | None = None) -> list[str]:
        """List active .md notes in _Handoff/, optionally filtered by a 2-5 letter uppercase tag."""
        _authorize()
        return store.list_notes(tag=tag)

    @mcp.tool()
    def read_handoff_note(filename: str) -> str:
        """Read a single .md note inside _Handoff/."""
        _authorize()
        return store.read_note(filename)

    @mcp.tool()
    def save_handoff_note(
        filename: str,
        content: str,
        status: Literal["draft", "approved"] = "draft",
        source: str = "web-planner",
    ) -> dict[str, str]:
        """Lint and atomically save a `<TAG> <name>.md` note in _Handoff/ with frontmatter."""
        _authorize()
        valid_name = validate_filename(filename)
        validate_content(content)
        rendered = ensure_frontmatter(content, status=status, source=source)
        validate_content(rendered)
        saved_name = store.save_note(valid_name, rendered)
        return {"saved": saved_name, "status": status, "backend": store.backend_name}

    @mcp.tool()
    def archive_handoff_note(filename: str) -> dict[str, str]:
        """Move an outdated note from _Handoff/ into _Handoff/old/ (never deletes)."""
        _authorize()
        archived_to = store.archive_note(filename)
        return {"archived_to": archived_to, "backend": store.backend_name}

    # --- v2 Unified Hub MCP tools ---

    @mcp.tool()
    def list_projects() -> list[dict[str, Any]]:
        """List known projects aggregated across _Snapshots/, _Inbox/, and _Runs/."""
        _authorize()

        def _valid_slugs(raw_slugs: list[str]) -> set[str]:
            valid: set[str] = set()
            for raw in raw_slugs:
                try:
                    valid.add(slugify_segment(raw, "project"))
                except LintError:
                    continue
            return valid

        snapshot_slugs = _valid_slugs(store.list_snapshots())
        inbox_plans = store.list_inbox_plans()
        run_slugs = _valid_slugs(store.list_run_projects())

        pending_by_project: dict[str, int] = {}
        for name in inbox_plans:
            try:
                proj_slug, _title_slug = validate_inbox_filename(name)
            except LintError:
                continue
            pending_by_project[proj_slug] = pending_by_project.get(proj_slug, 0) + 1

        all_slugs = sorted(snapshot_slugs | set(pending_by_project.keys()) | run_slugs)
        summaries: list[dict[str, Any]] = []
        for slug in all_slugs:
            has_snapshot = slug in snapshot_slugs
            snapshot_updated: str | None = None
            if has_snapshot:
                snap_text = store.read_snapshot(slug)
                if snap_text:
                    snapshot_updated = parse_frontmatter_fields(snap_text).get("updated") or None
            summaries.append(
                {
                    "project": slug,
                    "has_snapshot": has_snapshot,
                    "snapshot_updated": snapshot_updated,
                    "pending_plans": pending_by_project.get(slug, 0),
                    "run_count": store.count_runs(slug) if slug in run_slugs else 0,
                }
            )
        return summaries

    @mcp.tool()
    def read_project_context(project: str, include_runs: int = 3) -> dict[str, Any]:
        """Read a project's live 1-page Snapshot, up to 10 recent Colab Run Cards, and pending _Inbox plans."""
        _authorize()
        project_slug = slugify_segment(project, "project")
        limit = min(max(int(include_runs), 0), 10)

        snapshot = store.read_snapshot(project_slug)
        snapshot_updated: str | None = None
        snapshot_age_hours: float | None = None
        is_stale: bool | None = None
        if snapshot is not None:
            snapshot_updated = parse_frontmatter_fields(snapshot).get("updated") or None
            snapshot_age_hours = compute_age_hours(snapshot_updated) if snapshot_updated else None
            is_stale = (snapshot_age_hours > STALE_SNAPSHOT_HOURS) if snapshot_age_hours is not None else None

        return {
            "project": project_slug,
            "snapshot": snapshot,
            "snapshot_updated": snapshot_updated,
            "snapshot_age_hours": snapshot_age_hours,
            "is_stale": is_stale,
            "recent_runs": store.list_runs(project_slug, limit=limit),
            "pending_inbox_plans": store.list_inbox_plans(project_slug=project_slug),
        }

    @mcp.tool()
    def save_project_plan(
        project: str,
        title: str,
        content: str,
        status: Literal["draft", "approved"] = "draft",
        source: str = "web-planner",
    ) -> dict[str, str]:
        """Save or update a linted plan by plain project name inside _Inbox/."""
        _authorize()
        validate_content(content)
        project_slug, _title_slug, fname = make_inbox_filename(project, title)
        rendered = ensure_inbox_frontmatter(
            content,
            project=project,
            project_slug=project_slug,
            title=title,
            status=status,
            source=source,
        )
        validate_content(rendered)
        saved_name = store.save_inbox_plan(fname, rendered)
        return {
            "saved": f"_Inbox/{saved_name}",
            "project_slug": project_slug,
            "status": status,
            "backend": store.backend_name,
        }

    @mcp.tool()
    def read_project_plan(project: str, title: str) -> str:
        """Read an existing plain-name plan from _Inbox/."""
        _authorize()
        _project_slug, _title_slug, fname = make_inbox_filename(project, title)
        return store.read_inbox_plan(fname)

    @mcp.tool()
    def archive_project_plan(project: str, title: str) -> dict[str, str]:
        """Move an outdated or cancelled _Inbox/ plan into _Inbox/old/ (never deletes)."""
        _authorize()
        project_slug, _title_slug, fname = make_inbox_filename(project, title)
        archived_to = store.archive_inbox_plan(fname)
        return {
            "archived_to": archived_to,
            "project_slug": project_slug,
            "backend": store.backend_name,
        }

    return mcp


def create_app(
    backend: StorageBackend | None = None,
    auth: AuthProvider | None = None,
    allowed_email: str | None = None,
    mcp_path: str = "/mcp",
):
    """Build the stateless StreamableHTTP Starlette/ASGI application."""
    mcp = create_server(backend=backend, auth=auth, allowed_email=allowed_email)
    middleware: list[Middleware] = []
    if auth is not None and allowed_email:
        middleware.append(
            Middleware(AllowedEmailMiddleware, allowed_email=allowed_email, mcp_path=mcp_path)
        )
    return mcp.http_app(
        path=mcp_path,
        middleware=middleware or None,
        stateless_http=True,
        transport="streamable-http",
    )


def main() -> None:
    """Run the StreamableHTTP MCP server."""
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8765"))
    auth, allowed_email = build_google_auth()
    app = create_app(auth=auth, allowed_email=allowed_email, mcp_path="/mcp")
    uvicorn.run(
        app,
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
