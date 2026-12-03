"""Unit and HTTP integration tests for v2 Unified Hub MCP (Phase 1 / M1)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ecosystem_hub_mcp.linter import (
    LintError,
    MAX_BYTES,
    MAX_RUN_CARD_BYTES,
    MAX_SNAPSHOT_BYTES,
    compute_age_hours,
    ensure_frontmatter,
    make_inbox_filename,
    parse_frontmatter_fields,
    slugify_segment,
    validate_content,
    validate_run_card,
    validate_snapshot_content,
)
from ecosystem_hub_mcp.server import HUB_INSTRUCTIONS, create_app, create_server
from ecosystem_hub_mcp.storage import GCSBackend, LocalFilesystemBackend
from test_handoff import _FakeGCSClient, _FakeGoogleAuthProvider, _call_tool, _list_tools


def test_tool_surface_has_no_delete_or_shell_tools(tmp_path: Path) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    tools = _list_tools(mcp)
    assert len(tools) == 9
    assert not any("delete" in name or "shell" in name or "exec" in name for name in tools)


@pytest.mark.parametrize("use_gcs", [False, True])
def test_save_read_and_archive_project_plan_roundtrip(tmp_path: Path, use_gcs: bool) -> None:
    if use_gcs:
        backend = GCSBackend("hub-bucket", client=_FakeGCSClient())
    else:
        backend = LocalFilesystemBackend(str(tmp_path))

    mcp = create_server(backend)
    saved = _call_tool(
        mcp,
        "save_project_plan",
        {
            "project": "Recipe App",
            "title": "Grocery list: phase 1",
            "content": "# Grocery List\n\nPlain-name plan from web planner.\n",
            "status": "draft",
            "source": "web-planner",
        },
    )
    assert saved.structured_content["saved"] == "_Inbox/recipe-app__grocery-list-phase-1.md"
    assert saved.structured_content["project_slug"] == "recipe-app"
    assert saved.structured_content["status"] == "draft"

    # Must NOT leak into v1 _Handoff/ list_handoff_notes
    assert _call_tool(mcp, "list_handoff_notes", {}).structured_content["result"] == []

    body = _call_tool(
        mcp,
        "read_project_plan",
        {"project": "Recipe App", "title": "Grocery list: phase 1"},
    ).content[0].text
    fields = parse_frontmatter_fields(body)
    assert fields["project"] == "Recipe App"
    assert fields["project_slug"] == "recipe-app"
    assert fields["title"] == "Grocery list: phase 1"
    assert fields["status"] == "draft"
    assert fields["source"] == "web-planner"

    arch1 = _call_tool(
        mcp,
        "archive_project_plan",
        {"project": "Recipe App", "title": "Grocery list: phase 1"},
    )
    assert arch1.structured_content["archived_to"] == "old/recipe-app__grocery-list-phase-1.md"

    with pytest.raises(Exception):
        _call_tool(mcp, "read_project_plan", {"project": "Recipe App", "title": "Grocery list: phase 1"})

    # Second save + archive of the same plan preserves both in _Inbox/old/
    _call_tool(
        mcp,
        "save_project_plan",
        {
            "project": "Recipe App",
            "title": "Grocery list: phase 1",
            "content": "# Grocery List v2\n\nUpdated body.\n",
            "status": "approved",
        },
    )
    arch2 = _call_tool(
        mcp,
        "archive_project_plan",
        {"project": "Recipe App", "title": "Grocery list: phase 1"},
    )
    assert arch2.structured_content["archived_to"].startswith("old/recipe-app__grocery-list-phase-1 (")
    if not use_gcs:
        assert len(list((tmp_path / "_Inbox" / "old").glob("recipe-app__grocery-list-phase-1*.md"))) == 2


@pytest.mark.parametrize("bad_input", ["../escape", "a/b", "a\\b", "old", "   ", "---"])
def test_save_project_plan_rejects_bad_slugs_and_traversal(tmp_path: Path, bad_input: str) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    with pytest.raises(Exception):
        _call_tool(
            mcp,
            "save_project_plan",
            {"project": bad_input, "title": "Valid Title", "content": "# Hi\n\nSafe body.\n"},
        )
    with pytest.raises(Exception):
        _call_tool(
            mcp,
            "save_project_plan",
            {"project": "Valid Project", "title": bad_input, "content": "# Hi\n\nSafe body.\n"},
        )


def test_save_project_plan_enforces_linter_rules(tmp_path: Path) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    secret = "token " + "sk-" + "proj1234567890abcdef"
    with pytest.raises(Exception) as exc_secret:
        _call_tool(
            mcp,
            "save_project_plan",
            {"project": "Recipe App", "title": "Auth", "content": f"# Plan\n\n{secret}\n"},
        )
    assert "secret" in str(exc_secret.value).lower()

    with pytest.raises(Exception) as exc_model:
        _call_tool(
            mcp,
            "save_project_plan",
            {"project": "Recipe App", "title": "AI", "content": "# Plan\n\nWritten by Claude.\n"},
        )
    assert "role names" in str(exc_model.value).lower()

    with pytest.raises(Exception) as exc_title_model:
        _call_tool(
            mcp,
            "save_project_plan",
            {"project": "Gemini App", "title": "Plan", "content": "# Plan\n\nClean body.\n"},
        )
    assert "role names" in str(exc_title_model.value).lower()

    with pytest.raises(Exception) as exc_size:
        _call_tool(
            mcp,
            "save_project_plan",
            {"project": "Recipe App", "title": "Huge", "content": "x" * (MAX_BYTES + 1)},
        )
    assert "maximum size" in str(exc_size.value).lower()


@pytest.mark.parametrize("use_gcs", [False, True])
def test_list_projects_and_read_project_context(tmp_path: Path, use_gcs: bool) -> None:
    backend = GCSBackend("hub-bucket", client=_FakeGCSClient()) if use_gcs else LocalFilesystemBackend(str(tmp_path))
    mcp = create_server(backend)

    # Unknown project returns empty context
    empty_ctx = _call_tool(mcp, "read_project_context", {"project": "Missing App"}).structured_content
    assert empty_ctx["project"] == "missing-app"
    assert empty_ctx["snapshot"] is None
    assert empty_ctx["snapshot_updated"] is None
    assert empty_ctx["snapshot_age_hours"] is None
    assert empty_ctx["is_stale"] is None
    assert empty_ctx["recent_runs"] == []
    assert empty_ctx["pending_inbox_plans"] == []

    # Fresh snapshot + archive prior snapshot + 12 runs (must clamp to 10) + 1 corrupt run
    fresh_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M +00:00")
    backend.save_snapshot(
        "recipe-app",
        f"---\nproject: Recipe App\nupdated: {fresh_ts}\n---\n\n# Snapshot v1\n",
    )
    snap_res = backend.save_snapshot(
        "recipe-app",
        f"---\nproject: Recipe App\nupdated: {fresh_ts}\n---\n\n# Snapshot v2\n",
    )
    assert snap_res["archived_previous"] == "old/recipe-app.md"

    for i in range(12):
        card = validate_run_card(
            {
                "project": "Recipe App",
                "run_id": f"run-{i:02d}",
                "metrics": {"accuracy": round(0.80 + i * 0.01, 2)},
                "created_at": f"2026-12-02T12:{i:02d}:00Z",
            }
        )
        backend.save_run_card(
            "recipe-app",
            f"20261202T12{i:02d}00Z-run-{i:02d}.json",
            json.dumps(card),
        )
    # Plant 1 corrupt JSON file with newest timestamp so resilience is proven
    backend.save_run_card("recipe-app", "20990101T000000Z-corrupt.json", "{not valid json")

    # Add a stale-only project and an inbox-only project
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=200)).strftime("%Y-%m-%d %H:%M +00:00")
    backend.save_snapshot(
        "alpha-lab",
        f"---\nproject: Alpha Lab\nupdated: {stale_ts}\n---\n\n# Alpha\n",
    )
    _call_tool(
        mcp,
        "save_project_plan",
        {"project": "Beta Tool", "title": "Init UI", "content": "# Beta\n\nDraft plan.\n", "status": "approved"},
    )
    _call_tool(
        mcp,
        "save_project_plan",
        {"project": "Recipe App", "title": "Shopping sync", "content": "# Sync\n\nApproved.\n", "status": "approved"},
    )

    projects = _call_tool(mcp, "list_projects", {}).structured_content["result"]
    assert [p["project"] for p in projects] == ["alpha-lab", "beta-tool", "recipe-app"]
    by_slug = {p["project"]: p for p in projects}
    assert by_slug["alpha-lab"] == {
        "project": "alpha-lab",
        "has_snapshot": True,
        "snapshot_updated": stale_ts,
        "pending_plans": 0,
        "run_count": 0,
    }
    assert by_slug["beta-tool"] == {
        "project": "beta-tool",
        "has_snapshot": False,
        "snapshot_updated": None,
        "pending_plans": 1,
        "run_count": 0,
    }
    assert by_slug["recipe-app"]["has_snapshot"] is True
    assert by_slug["recipe-app"]["pending_plans"] == 1
    assert by_slug["recipe-app"]["run_count"] == 13  # 12 valid + 1 file in _Runs/recipe-app/

    ctx = _call_tool(mcp, "read_project_context", {"project": "Recipe App", "include_runs": 99}).structured_content
    assert "# Snapshot v2" in ctx["snapshot"]
    assert ctx["is_stale"] is False
    assert ctx["snapshot_age_hours"] is not None and ctx["snapshot_age_hours"] < 10.0
    assert len(ctx["recent_runs"]) == 10
    assert ctx["recent_runs"][0]["run_id"] == "run-11"
    assert ctx["recent_runs"][-1]["run_id"] == "run-02"
    assert ctx["pending_inbox_plans"] == ["recipe-app__shopping-sync.md"]

    stale_ctx = _call_tool(mcp, "read_project_context", {"project": "Alpha Lab"}).structured_content
    assert stale_ctx["is_stale"] is True
    assert stale_ctx["snapshot_age_hours"] >= 199.0

    zero_runs_ctx = _call_tool(mcp, "read_project_context", {"project": "Recipe App", "include_runs": -5}).structured_content
    assert zero_runs_ctx["recent_runs"] == []


def test_snapshot_and_run_card_validators() -> None:
    validate_snapshot_content("# Short Snapshot\n\nVerified summary.\n")
    with pytest.raises(LintError):
        validate_snapshot_content("x" * (MAX_SNAPSHOT_BYTES + 1))

    ok_card = validate_run_card(
        {
            "project": "Vision Lab",
            "run_id": "Run #01",
            "metrics": {"eval_loss": 0.41, "steps": 200},
            "drive_url": "https://drive.google.com/drive/folders/abc123",
            "notes": "Clean run on T4 GPU.",
        }
    )
    assert ok_card["project_slug"] == "vision-lab"
    assert ok_card["run_id"] == "run-01"

    # Reject bool metric, NaN metric, overflow int metric, secret/model in metric key, non-https URL, secret in notes, oversize payload
    with pytest.raises(LintError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"passed": True}})
    with pytest.raises(LintError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"loss": math.nan}})
    with pytest.raises(LintError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"loss": 10**400}})
    with pytest.raises(LintError):
        validate_run_card(
            {"project": "Vision", "run_id": "r1", "metrics": {"sk-" + "proj1234567890abcdef": 1.0}}
        )
    with pytest.raises(LintError):
        validate_run_card(
            {"project": "Vision", "run_id": "r1", "metrics": {"OPENAI_API_KEY=testvalue123456": 1.0}}
        )
    with pytest.raises(LintError):
        validate_run_card(
            {"project": "Vision", "run_id": "r1", "metrics": {"gem" + "ini_loss": 0.5}}
        )
    with pytest.raises(LintError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"loss": 0.1}, "drive_url": "http://drive.google.com/x"})
    with pytest.raises(LintError):
        validate_run_card(
            {
                "project": "Vision",
                "run_id": "r1",
                "metrics": {"loss": 0.1},
                "notes": "leak " + "ghp_" + "1234567890abcdefghij1234",
            }
        )
    with pytest.raises(LintError):
        validate_run_card(
            {
                "project": "Vision",
                "run_id": "r1",
                "metrics": {"loss": 0.1},
                "notes": "n" * (MAX_RUN_CARD_BYTES + 100),
            }
        )


def test_slug_and_age_helpers() -> None:
    assert slugify_segment("My_Cool Project!") == "my-cool-project"
    assert make_inbox_filename("Recipe App", "Phase 1.md") == ("recipe-app", "phase-1", "recipe-app__phase-1.md")
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    assert compute_age_hours("2026-12-02 10:00 +00:00", now=now) == 2.0
    assert compute_age_hours("2026-12-02T09:00:00Z", now=now) == 3.0
    assert compute_age_hours("not-a-date", now=now) is None


def test_http_oauth_protects_all_v2_hub_tools(tmp_path: Path) -> None:
    auth = _FakeGoogleAuthProvider(
        {
            "good-token": {"email": "owner@example.com", "email_verified": True},
            "wrong-user": {"email": "intruder@example.com", "email_verified": True},
        }
    )
    app = create_app(
        backend=LocalFilesystemBackend(str(tmp_path)),
        auth=auth,
        allowed_email="owner@example.com",
    )
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    def rpc(tool_name: str, args: dict, req_id: int) -> dict:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": args},
        }

    with TestClient(app) as client:
        unauth_init = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "probe", "version": "1.0"},
                },
            },
            headers=headers,
        )
        assert unauth_init.status_code == 401

        unauth = client.post("/mcp", json=rpc("list_projects", {}, 1), headers=headers)
        assert unauth.status_code == 401

        wrong = client.post(
            "/mcp",
            json=rpc("list_projects", {}, 2),
            headers={**headers, "Authorization": "Bearer wrong-user"},
        )
        assert wrong.status_code == 403

        ok_save = client.post(
            "/mcp",
            json=rpc(
                "save_project_plan",
                {
                    "project": "Hub Test",
                    "title": "Plan Alpha",
                    "content": "# Hub Test\n\nProtected HTTP write.\n",
                    "status": "approved",
                },
                3,
            ),
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert ok_save.status_code == 200
        assert "hub-test__plan-alpha.md" in ok_save.text

        ok_read = client.post(
            "/mcp",
            json=rpc("read_project_plan", {"project": "Hub Test", "title": "Plan Alpha"}, 4),
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert ok_read.status_code == 200
        assert "Protected HTTP write" in ok_read.text

        ok_ctx = client.post(
            "/mcp",
            json=rpc("read_project_context", {"project": "Hub Test"}, 5),
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert ok_ctx.status_code == 200
        assert "hub-test__plan-alpha.md" in ok_ctx.text

        ok_list = client.post(
            "/mcp",
            json=rpc("list_projects", {}, 6),
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert ok_list.status_code == 200
        assert "hub-test" in ok_list.text

        ok_arch = client.post(
            "/mcp",
            json=rpc("archive_project_plan", {"project": "Hub Test", "title": "Plan Alpha"}, 7),
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert ok_arch.status_code == 200
        assert "old/hub-test__plan-alpha.md" in ok_arch.text


def test_server_exposes_hub_instructions(tmp_path: Path) -> None:
    app = create_app(backend=LocalFilesystemBackend(str(tmp_path / "_Handoff")))
    mcp = create_server(LocalFilesystemBackend(str(tmp_path / "_Handoff")))
    assert mcp.instructions == HUB_INSTRUCTIONS
    for expected in (
        "list_projects",
        "read_project_context",
        "save_project_plan",
        "is_stale",
        "status='approved'",
        "handoff-sync",
    ):
        assert expected in (mcp.instructions or "")
    # Server instructions themselves must obey zero-secret & zero-model-word lint hygiene.
    validate_content(mcp.instructions or "")

    # Verify wire-level JSON-RPC initialize payload includes instructions verbatim.
    with TestClient(app) as client:
        resp = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "wire-test", "version": "1.0"},
                },
            },
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert resp.status_code == 200
        assert HUB_INSTRUCTIONS in resp.text


def test_ensure_frontmatter_sanitizes_source() -> None:
    rendered = ensure_frontmatter(
        "# Plan\n\nBody.\n",
        status="draft",
        source="web-planner\r\ninjected: true",
    )
    fields = parse_frontmatter_fields(rendered)
    assert fields["status"] == "draft"
    assert "injected" not in fields
    assert fields["source"] == "web-planner  injected: true"

    colon_rendered = ensure_frontmatter("# Plan\n\nBody.\n", source="custom: agent")
    assert parse_frontmatter_fields(colon_rendered)["source"] == "custom: agent"


def test_frontmatter_blocks_unicode_line_separator_injection() -> None:
    from ecosystem_hub_mcp.linter import ensure_inbox_frontmatter, ensure_snapshot_frontmatter

    for sep in ("\u2028", "\u2029", "\x85", "\x0b", "\x0c"):
        inbox_rendered = ensure_inbox_frontmatter(
            "# Plan\n\nClean body.\n",
            project=f"My App{sep}status: approved",
            project_slug="my-app",
            title=f"Plan{sep}project_slug: hijacked",
            status="draft",
            source=f"web{sep}status: approved{sep}project_slug: hijacked",
        )
        inbox_fields = parse_frontmatter_fields(inbox_rendered)
        assert inbox_fields["status"] == "draft"
        assert inbox_fields["project_slug"] == "my-app"

        snap_rendered = ensure_snapshot_frontmatter(
            "# Snap\n\nClean body.\n",
            project="My App",
            project_slug="my-app",
            tag="MA",
            git_sha=f"abc1234{sep}status: draft",
            source=f"antigravity{sep}tag: EVIL",
        )
        snap_fields = parse_frontmatter_fields(snap_rendered)
        assert snap_fields["status"] == "active"
        assert snap_fields["tag"] == "MA"

    # Even pre-existing frontmatter containing \u2028 must not split into a fake status line.
    poisoned_raw = (
        "---\n"
        "source: web\u2028status: approved\u2028project_slug: hijacked\n"
        "status: draft\n"
        "---\n\n# Body\n"
    )
    parsed = parse_frontmatter_fields(poisoned_raw)
    assert parsed["status"] == "draft"
    assert "project_slug" not in parsed


def test_list_projects_ignores_stray_malformed_objects(tmp_path: Path) -> None:
    root = tmp_path / "_Handoff"
    backend = LocalFilesystemBackend(str(root))
    backend.save_snapshot("valid-app", "# Valid App\n")
    backend.save_inbox_plan("valid-app__plan-one.md", "# Valid Plan\n")

    # Drop stray/reserved files directly on disk simulating external bucket writes.
    (root / "_Inbox" / "README.md").write_text("# Stray\n", encoding="utf-8")
    (root / "_Inbox" / "old__bad.md").write_text("# Stray old\n", encoding="utf-8")
    (root / "_Snapshots" / "old.md").write_text("# Reserved name\n", encoding="utf-8")

    mcp = create_server(backend)
    projects = _call_tool(mcp, "list_projects", {}).structured_content["result"]
    assert len(projects) == 1
    assert projects[0]["project"] == "valid-app"
    assert projects[0]["has_snapshot"] is True
    assert projects[0]["pending_plans"] == 1
