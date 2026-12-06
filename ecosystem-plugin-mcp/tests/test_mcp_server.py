"""Tests for the 8-tool MCP App server, CAS workflow, resource CSP, and visibility metadata."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from ecosystem_plugin_mcp.mcp_server import APP_ONLY_META, UI_RESOURCE_URI, create_server


def _run(coro):
    return asyncio.run(coro)


def test_server_exposes_exact_8_tools_and_dashboard_resource(tmp_path: Path) -> None:
    reg_path = tmp_path / "projects.json"
    reg_path.write_text(json.dumps({"version": 1, "projects": {}}), encoding="utf-8")
    server = create_server(
        registry_path=str(reg_path),
        state_dir=tmp_path / "state",
        plugin_data_dir=tmp_path / "plugin-data",
    )

    tools = _run(server.list_tools())
    by_name = {t.name: t for t in tools}
    assert set(by_name.keys()) == {
        "open_ecosystem_dashboard",
        "app_get_state",
        "app_sync_now",
        "app_preview_mutation",
        "app_confirm_mutation",
        "app_generate_detour_prompt",
        "app_save_ui_prefs",
        "app_tail_job_log",
    }

    open_meta = by_name["open_ecosystem_dashboard"].meta or {}
    assert open_meta["ui"]["resourceUri"] == UI_RESOURCE_URI
    entrypoints = open_meta["com.google.antigravity/ui"]["entrypoints"]
    assert {e["type"] for e in entrypoints} == {"aux_pane", "global"}

    for app_tool in (
        "app_get_state",
        "app_sync_now",
        "app_preview_mutation",
        "app_confirm_mutation",
        "app_generate_detour_prompt",
        "app_save_ui_prefs",
        "app_tail_job_log",
    ):
        assert (by_name[app_tool].meta or {}) == APP_ONLY_META

    resources = _run(server.list_resources())
    ui_res = next(r for r in resources if str(r.uri) == UI_RESOURCE_URI)
    assert ui_res.mime_type == "text/html;profile=mcp-app"

    html = _run(server.read_resource(UI_RESOURCE_URI)).contents[0].content
    assert "Google Ecosystem Dashboard" in html
    assert len(html.encode("utf-8")) <= 409_600


def test_dashboard_mutation_cas_roundtrip_and_sync_tool(tmp_path: Path) -> None:
    repo = tmp_path / "alpha"
    handoff = repo / ".handoff"
    handoff.mkdir(parents=True)
    reg_path = tmp_path / "projects.json"
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "alpha": {
                        "project": "Alpha",
                        "tag": "ALP",
                        "repo": str(repo),
                        "obsidian_enabled": False,
                        "handoff_dir": str(handoff),
                        "handoff_mode": "1A-github",
                        "hub_repo": "owner/hub",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    server = create_server(
        registry_path=str(reg_path),
        state_dir=tmp_path / "state",
        plugin_data_dir=tmp_path / "plugin-data",
        sync_runner=lambda **_kw: {"ok": True, "status": "completed", "landed": 1, "not_modified_304": 0},
    )

    dash = _run(server.call_tool("open_ecosystem_dashboard", {}))
    assert "1 project(s)" in dash.content[0].text
    assert dash.structured_content["poll_interval"] == "1m"

    preview = _run(
        server.call_tool(
            "app_preview_mutation",
            {"action": "set_project_mode", "payload": {"project_slug": "alpha", "execution_mode": "auto_branch"}},
        )
    ).structured_content
    assert preview["state_revision"] == 1

    # Simulate external projects.json change on disk before confirm -> CAS must reject!
    reg_path.write_text(json.dumps({"version": 1, "projects": {"alpha": {"project": "Modified"}}}), encoding="utf-8")
    with pytest.raises(Exception, match="projects.json changed on disk"):
        _run(server.call_tool("app_confirm_mutation", {"approval_id": preview["approval_id"]}))

    # Fresh preview + confirm succeeds
    preview2 = _run(
        server.call_tool(
            "app_preview_mutation",
            {"action": "set_poll_interval", "payload": {"interval": "5m"}},
        )
    ).structured_content
    confirmed = _run(
        server.call_tool(
            "app_confirm_mutation",
            {
                "approval_id": preview2["approval_id"],
                "expected_revision": preview2["state_revision"],
                "expected_projects_sha256": preview2["projects_json_sha256"],
            },
        )
    ).structured_content
    assert confirmed["poll_interval"] == "5m"
    assert confirmed["state_revision"] == 2

    sync_res = _run(server.call_tool("app_sync_now", {"project_slug": "alpha"})).structured_content
    assert sync_res["landed"] == 1

    prefs = _run(
        server.call_tool("app_save_ui_prefs", {"active_tab": "research", "selected_project": "alpha"})
    ).structured_content
    assert prefs["active_tab"] == "research"


def test_helper_credential_present_checks_actual_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg_path = tmp_path / "projects.json"
    reg_path.write_text(json.dumps({"version": 1, "projects": {}}), encoding="utf-8")
    server = create_server(
        registry_path=str(reg_path),
        state_dir=tmp_path / "state",
        plugin_data_dir=tmp_path / "plugin-data",
    )

    monkeypatch.delenv("TEST_HELPER_KEY", raising=False)
    prev = _run(
        server.call_tool(
            "app_preview_mutation",
            {
                "action": "configure_helper",
                "payload": {
                    "mode": "triage_preview",
                    "provider": "openai_compatible",
                    "endpoint": "https://openrouter.ai/api/v1",
                    "model_id": "small-model",
                    "credential_env": "TEST_HELPER_KEY",
                },
            },
        )
    ).structured_content
    confirmed = _run(
        server.call_tool(
            "app_confirm_mutation",
            {"approval_id": prev["approval_id"], "expected_revision": prev["state_revision"]},
        )
    ).structured_content
    assert confirmed["small_helper"]["credential_env"] == "TEST_HELPER_KEY"
    assert confirmed["small_helper"]["credential_present"] is False

    monkeypatch.setenv("TEST_HELPER_KEY", "dummy-value")
    state_after = _run(server.call_tool("app_get_state", {})).structured_content
    assert state_after["small_helper"]["credential_present"] is True


def test_detour_prompt_tail_log_and_future_milestone_gates(tmp_path: Path) -> None:
    repo = tmp_path / "alpha"
    (repo / ".handoff").mkdir(parents=True)
    reg_path = tmp_path / "projects.json"
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "alpha": {
                        "project": "Alpha",
                        "tag": "ALP",
                        "repo": str(repo),
                        "obsidian_enabled": False,
                        "handoff_dir": str(repo / ".handoff"),
                        "handoff_mode": "1A-github",
                        "hub_repo": "owner/hub",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    (state_dir / "logs").mkdir(parents=True)
    (state_dir / "logs" / "sample.log").write_text("line1\nline2\n", encoding="utf-8")

    server = create_server(
        registry_path=str(reg_path),
        state_dir=state_dir,
        plugin_data_dir=tmp_path / "plugin-data",
    )
    detour = _run(
        server.call_tool("app_generate_detour_prompt", {"project_slug": "alpha", "goal": "Add metrics"})
    ).structured_content
    assert "projects/alpha/snapshot.md" in detour["prompt"]
    assert "Add metrics" in detour["prompt"]

    tailed = _run(
        server.call_tool("app_tail_job_log", {"job_id": "sample", "byte_offset": 0})
    ).structured_content
    assert tailed["exists"] and tailed["chunk"] == "line1\nline2\n" and tailed["eof"]

    for deferred_action in ("approve_and_build", "start_deep_research", "refresh_merged_snapshot"):
        if deferred_action == "refresh_merged_snapshot":
            prev = _run(
                server.call_tool("app_preview_mutation", {"action": deferred_action, "payload": {}})
            ).structured_content
            confirmed = _run(
                server.call_tool("app_confirm_mutation", {"approval_id": prev["approval_id"]})
            ).structured_content
            assert confirmed["ok"] is True and confirmed["refresh"]["checked"] == 0
        else:
            with pytest.raises(Exception):
                _run(server.call_tool("app_preview_mutation", {"action": deferred_action, "payload": {}}))

    with pytest.raises(Exception, match="Unsupported mutation action"):
        _run(server.call_tool("app_preview_mutation", {"action": "nuke_repo", "payload": {}}))

    # Triage rough note mutation works deterministically when helper=off
    triage_prev = _run(
        server.call_tool(
            "app_preview_mutation",
            {"action": "triage_rough_note", "payload": {"text": "Fix alpha build bug"}},
        )
    ).structured_content
    triage_res = _run(
        server.call_tool("app_confirm_mutation", {"approval_id": triage_prev["approval_id"]})
    ).structured_content
    assert triage_res["triage"]["suggested_slug"] == "alpha"
    assert triage_res["triage"]["used_model"] is False

    # Poll interval change auto-updates an already-installed hub-watcher sidecar.json without touching config.json
    # AND preserves existing wake mode (Mode 1 '--wake none' stays '--wake none'; Mode 2 '--wake review' stays 'review').
    sidecar_cfg = tmp_path / "agy-cfg"
    sidecar_file = sidecar_cfg / "sidecars" / "hub-watcher" / "sidecar.json"
    sidecar_file.parent.mkdir(parents=True)
    sidecar_file.write_text(
        '{"args": ["auto-pull", "--wake", "none", "CRON_TZ=UTC */5 * * * *"]}\n',
        encoding="utf-8",
    )
    server2 = create_server(
        registry_path=str(reg_path),
        state_dir=state_dir,
        plugin_data_dir=tmp_path / "plugin-data",
        sidecar_config_dir=sidecar_cfg,
    )
    poll_prev = _run(
        server2.call_tool("app_preview_mutation", {"action": "set_poll_interval", "payload": {"interval": "15m"}})
    ).structured_content
    poll_conf = _run(
        server2.call_tool("app_confirm_mutation", {"approval_id": poll_prev["approval_id"]})
    ).structured_content
    assert poll_conf["sidecar_updated"] is True
    assert poll_conf["sidecar_wake"] == "none"
    updated_sidecar_text = sidecar_file.read_text(encoding="utf-8")
    assert "*/15 * * * *" in updated_sidecar_text
    assert '"none"' in updated_sidecar_text
    assert '"review"' not in updated_sidecar_text
    assert not (sidecar_cfg / "config.json").exists()

    # Now switch installed sidecar to Mode 2 ('--wake review') and confirm cadence change preserves 'review'
    sidecar_file.write_text(
        '{"args": ["auto-pull", "--wake", "review", "CRON_TZ=UTC */15 * * * *"]}\n',
        encoding="utf-8",
    )
    poll_prev2 = _run(
        server2.call_tool("app_preview_mutation", {"action": "set_poll_interval", "payload": {"interval": "5m"}})
    ).structured_content
    poll_conf2 = _run(
        server2.call_tool("app_confirm_mutation", {"approval_id": poll_prev2["approval_id"]})
    ).structured_content
    assert poll_conf2["sidecar_updated"] is True
    assert poll_conf2["sidecar_wake"] == "review"
    assert '"review"' in sidecar_file.read_text(encoding="utf-8")

    # Reject raw secret key at preview time before minting any approval token
    with pytest.raises(Exception, match="credential_env"):
        _run(
            server.call_tool(
                "app_preview_mutation",
                {
                    "action": "configure_helper",
                    "payload": {
                        "mode": "triage_preview",
                        "provider": "openai_compatible",
                        "endpoint": "https://openrouter.ai/api/v1",
                        "model_id": "m1",
                        "credential_env": "sk-" + "rawtoken1234567890",
                    },
                },
            )
        )
