"""Tests for token-scoped ETags, Sync Now locking, schedule rendering, notes & logs."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ecosystem_hub_mcp.auto_handoff import NonBlockingFileLock
from ecosystem_plugin_mcp.poller import (
    MAX_LOG_CHUNK_BYTES,
    generate_detour_prompt,
    list_local_handoff_notes,
    load_canonical_projects,
    read_job_log_chunk,
    render_plugin_schedule,
    scoped_etag_key,
    sync_now,
    token_fingerprint,
)
from ecosystem_plugin_mcp.state import DispatchLedger, StateValidationError


def test_scoped_etag_key_rotates_on_token_change() -> None:
    fp1 = token_fingerprint("tok_a")
    fp2 = token_fingerprint("tok_b")
    assert fp1 != fp2
    assert token_fingerprint("") == "anon"
    assert scoped_etag_key("tree", "owner/hub", "main", fp1) != scoped_etag_key(
        "tree", "owner/hub", "main", fp2
    )


def test_sync_now_respects_lock_contention_and_records_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    with NonBlockingFileLock(state_dir / "auto-handoff.lock") as held:
        assert held.acquired
        locked_res = sync_now(state_dir=state_dir)
        assert locked_res["status"] == "locked"

    # Also verify run_auto_pull's internal locked_skipped maps cleanly without double-locking.
    monkeypatch.setattr(
        "ecosystem_plugin_mcp.poller.run_auto_pull",
        lambda **_kwargs: {"ok": True, "status": "locked_skipped", "hubs": []},
    )
    mapped_res = sync_now(state_dir=state_dir)
    assert mapped_res["status"] == "locked"

    monkeypatch.setattr(
        "ecosystem_plugin_mcp.poller.run_auto_pull",
        lambda **_kwargs: {
            "ok": False,
            "status": "completed",
            "hubs": [
                {
                    "hub": "owner/hub",
                    "projects": ["alpha"],
                    "status": "error",
                    "error": "rate_limit",
                }
            ],
        },
    )
    err_res = sync_now(state_dir=state_dir, project_slug="alpha")
    assert not err_res["ok"]
    entries = DispatchLedger(state_dir).load()["entries"]
    assert entries["alpha:sync-poll"]["strikes"] == 1


def test_render_plugin_schedule_supports_1m_and_manual(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg"
    reg_path = tmp_path / "projects.json"
    repo_dir = tmp_path / "repo"
    handoff_dir = repo_dir / ".handoff"
    handoff_dir.mkdir(parents=True)
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "alpha": {
                        "project": "Alpha",
                        "tag": "ALP",
                        "repo": str(repo_dir),
                        "obsidian_enabled": False,
                        "handoff_dir": str(handoff_dir),
                        "handoff_mode": "1A-github",
                        "hub_repo": "owner/hub",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    r1 = render_plugin_schedule(
        "1m", wake="review", registry_path=str(reg_path), config_dir=cfg_dir, install=False, dry_run=True
    )
    sidecar_json = next(iter(r1["files"].values()))
    parsed = json.loads(sidecar_json)
    assert "*/1 * * * *" in parsed["args"][0]
    assert "agent_permissions" in parsed
    assert "workspace_uris" not in parsed["agent_permissions"]
    grants = parsed["agent_permissions"]["access_grants"]
    assert grants and all(isinstance(g, str) and g.startswith("read_file(") for g in grants)
    assert not (cfg_dir / "config.json").exists()

    rm = render_plugin_schedule("manual")
    assert rm["installed"] is False and rm["interval"] == "manual"


def test_list_local_notes_and_detour_prompt_skip_symlinks_and_aliases(tmp_path: Path) -> None:
    vault = tmp_path / "Vault"
    obsidian_handoff = vault / "_Handoff"
    obsidian_handoff.mkdir(parents=True)
    plain_handoff = tmp_path / "plain" / ".handoff"
    plain_handoff.mkdir(parents=True)

    (obsidian_handoff / "ALP plan - one-20261206-1000.md").write_text(
        "---\nproject_slug: alpha\ntitle: First Plan\nstatus: approved\nupdated: 2026-12-06\n---\n\n# Goal\nTest\n",
        encoding="utf-8",
    )
    (plain_handoff / "BET plan - two-20261206-1100.md").write_text(
        "---\nproject_slug: beta\ntitle: Plain Plan\nstatus: draft\n---\n\n# Goal\nTest\n",
        encoding="utf-8",
    )
    outside = tmp_path / "secret.md"
    outside.write_text("# Do not read", encoding="utf-8")
    os.symlink(outside, obsidian_handoff / "ALP symlink.md")

    reg_path = tmp_path / "projects.json"
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "alpha": {
                        "project": "Alpha App",
                        "tag": "ALP",
                        "repo": str(tmp_path / "alpha"),
                        "vault": str(vault),
                        "handoff_mode": "1A-github",
                        "hub_repo": "owner/hub",
                        "notebook_id": "nb-123",
                    },
                    "alpha-alias": {"alias_of": "alpha"},
                    "beta": {
                        "project": "Beta App",
                        "tag": "BET",
                        "repo": str(tmp_path / "plain"),
                        "obsidian_enabled": False,
                        "handoff_dir": str(plain_handoff),
                        "handoff_mode": "1A-github",
                        "hub_repo": "owner/hub",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    _, sha, canonical = load_canonical_projects(str(reg_path))
    assert len(sha) == 64
    assert list(canonical.keys()) == ["alpha", "beta"]

    notes = list_local_handoff_notes(canonical)
    assert {n["filename"] for n in notes} == {
        "ALP plan - one-20261206-1000.md",
        "BET plan - two-20261206-1100.md",
    }

    detour = generate_detour_prompt(canonical, project_slug="alpha", goal="Add health check")
    assert "projects/alpha/snapshot.md" in detour["prompt"]
    assert "nb-123" in detour["prompt"]


def test_read_job_log_chunk_bounds_and_safety(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    log_file = logs_dir / "job-1.log"
    log_file.write_bytes(b"A" * (MAX_LOG_CHUNK_BYTES + 100))

    c1 = read_job_log_chunk(tmp_path, "job-1", byte_offset=0)
    assert c1["exists"] and len(c1["chunk"]) == MAX_LOG_CHUNK_BYTES and not c1["eof"]
    c2 = read_job_log_chunk(tmp_path, "job-1", byte_offset=c1["next_offset"])
    assert len(c2["chunk"]) == 100 and c2["eof"]

    with pytest.raises(StateValidationError):
        read_job_log_chunk(tmp_path, "../escape")

    # Symlink log refusal (escaping and in-directory)
    outside = tmp_path / "outside.log"
    outside.write_text("SECRET\n", encoding="utf-8")
    sym_log = logs_dir / "sym-job.log"
    os.symlink(outside, sym_log)
    with pytest.raises(StateValidationError):
        read_job_log_chunk(tmp_path, "sym-job")

    in_dir_sym = logs_dir / "sym-inside.log"
    os.symlink(log_file, in_dir_sym)
    with pytest.raises(StateValidationError):
        read_job_log_chunk(tmp_path, "sym-inside")

    missing_res = read_job_log_chunk(tmp_path, "does-not-exist")
    assert not missing_res["exists"] and missing_res["eof"]

    with pytest.raises(StateValidationError):
        read_job_log_chunk(tmp_path, "job-1", byte_offset=-1)
