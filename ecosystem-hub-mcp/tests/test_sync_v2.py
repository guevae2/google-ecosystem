"""Tests for v2 sync auto-tagging, push-snapshot, log-run, and Notebook dedup."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ecosystem_hub_mcp.linter import (
    LintError,
    MAX_SNAPSHOT_BYTES,
    parse_frontmatter_fields,
    should_create_notebook_source,
)
from ecosystem_hub_mcp.server import create_server
from ecosystem_hub_mcp.storage import GCSBackend, LocalFilesystemBackend
from ecosystem_hub_mcp.sync import log_run_card, main as sync_main, push_snapshot, sync_gcs_to_local
from test_handoff import _FakeGCSClient, _call_tool


def _write_registry(reg_path: Path, projects: dict) -> None:
    reg_path.write_text(json.dumps({"version": 1, "projects": projects}, indent=2), encoding="utf-8")


def test_pull_include_inbox_auto_tags_and_archives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "Obsidian Vault"
    proj_folder = vault / "Recipe App"
    handoff_dir = vault / "_Handoff"
    proj_folder.mkdir(parents=True)
    handoff_dir.mkdir(parents=True)

    reg_path = tmp_path / "projects.json"
    _write_registry(
        reg_path,
        {
            "recipe-app": {
                "project": "Recipe App",
                "tag": "RA",
                "repo": str(tmp_path / "repo"),
                "vault": str(vault),
                "folder": str(proj_folder),
            }
        },
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_path))

    gcs = GCSBackend("hub-bucket", client=_FakeGCSClient())
    local = LocalFilesystemBackend(str(handoff_dir))
    mcp = create_server(gcs)

    # Save an approved plan and a draft plan into remote _Inbox/
    _call_tool(
        mcp,
        "save_project_plan",
        {
            "project": "Recipe App",
            "title": "Cloud sync",
            "content": "# Cloud Sync\n\nApproved plan v1.\n",
            "status": "approved",
        },
    )
    _call_tool(
        mcp,
        "save_project_plan",
        {
            "project": "Recipe App",
            "title": "Future draft",
            "content": "# Draft\n\nStill exploring.\n",
            "status": "draft",
        },
    )

    # Pre-populate an older local file with the target name to verify archiving to _Handoff/old/.
    local.save_note("RA plan - cloud-sync.md", "---\nstatus: approved\n---\n\n# Old version\n")

    summary = sync_gcs_to_local(gcs, local, status_filter="approved", include_inbox=True)
    assert summary["unmatched_projects"] == []
    assert summary["inbox_auto_tagged"] == [
        {"from": "_Inbox/recipe-app__cloud-sync.md", "to": "RA plan - cloud-sync.md", "tag": "RA"}
    ]
    assert summary["inbox_archived"] == ["old/recipe-app__cloud-sync.md"]
    assert summary["archived_previous"] == ["old/RA plan - cloud-sync.md"]
    assert any(item["filename"] == "_Inbox/recipe-app__future-draft.md" for item in summary["skipped_status"])

    # Local _Handoff/ has the new tagged file + archived older version; remote _Inbox only keeps the draft.
    assert "Approved plan v1." in local.read_note("RA plan - cloud-sync.md")
    assert (handoff_dir / "old" / "RA plan - cloud-sync.md").is_file()
    assert gcs.list_inbox_plans() == ["recipe-app__future-draft.md"]


def test_pull_include_inbox_unmatched_and_stale_path_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "Vault"
    handoff_dir = vault / "_Handoff"
    handoff_dir.mkdir(parents=True)

    # Point "stale-app" to a deleted directory so registry lookup must fail closed.
    reg_path = tmp_path / "projects.json"
    _write_registry(
        reg_path,
        {
            "stale-app": {
                "project": "Stale App",
                "tag": "SA",
                "repo": str(tmp_path / "missing-repo"),
                "vault": str(vault),
                "folder": str(vault / "Missing Folder"),
            }
        },
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_path))

    gcs = GCSBackend("hub-bucket", client=_FakeGCSClient())
    local = LocalFilesystemBackend(str(handoff_dir))
    mcp = create_server(gcs)

    _call_tool(
        mcp,
        "save_project_plan",
        {
            "project": "Brand New Idea",
            "title": "Kickoff",
            "content": "# Brand New\n\nNo repo yet.\n",
            "status": "approved",
        },
    )
    _call_tool(
        mcp,
        "save_project_plan",
        {
            "project": "Stale App",
            "title": "Fix",
            "content": "# Stale\n\nFolder missing.\n",
            "status": "approved",
        },
    )

    summary = sync_gcs_to_local(gcs, local, status_filter="approved", include_inbox=True)
    assert local.list_notes() == []
    assert summary["inbox_auto_tagged"] == []
    assert sorted(u["project_slug"] for u in summary["unmatched_projects"]) == ["brand-new-idea", "stale-app"]
    assert gcs.list_inbox_plans() == ["brand-new-idea__kickoff.md", "stale-app__fix.md"]


def test_push_snapshot_validates_archives_and_cli(tmp_path: Path, capsys) -> None:
    hub_dir = tmp_path / "hub"
    backend = LocalFilesystemBackend(str(hub_dir))

    res1 = push_snapshot(
        backend,
        project="Recipe App",
        tag="RA",
        content="# Recipe App Snapshot\n\nPhase 1 shipped.\n",
        git_sha="abc1234",
    )
    assert res1["pushed"] == "_Snapshots/recipe-app.md"
    assert res1["archived_previous"] is None

    snap_file = tmp_path / "snapshot.md"
    snap_file.write_text("# Recipe App Snapshot\n\nPhase 2 ready.\n", encoding="utf-8")
    rc = sync_main(
        [
            "push-snapshot",
            "--local-hub",
            str(hub_dir),
            "--project",
            "Recipe App",
            "--tag",
            "RA",
            "--file",
            str(snap_file),
            "--git-sha",
            "def5678",
        ]
    )
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["archived_previous"] == "old/recipe-app.md"

    stored = backend.read_snapshot("recipe-app")
    assert stored is not None
    fields = parse_frontmatter_fields(stored)
    assert fields["tag"] == "RA"
    assert fields["git_sha"] == "def5678"
    assert fields["status"] == "active"

    # Reject oversize snapshot (> 16 KiB) and secret-containing snapshot
    with pytest.raises(LintError):
        push_snapshot(backend, project="Recipe App", tag="RA", content="x" * (MAX_SNAPSHOT_BYTES + 1))

    secret = "leak " + "sk-" + "proj1234567890abcdef"
    with pytest.raises(LintError):
        push_snapshot(backend, project="Recipe App", tag="RA", content=f"# Snap\n\n{secret}\n")


def test_log_run_card_cli_and_validation(tmp_path: Path, capsys) -> None:
    hub_dir = tmp_path / "hub"
    backend = LocalFilesystemBackend(str(hub_dir))

    run_json = tmp_path / "run.json"
    run_json.write_text(
        json.dumps(
            {
                "project": "Vision Lab",
                "run_id": "Run 01",
                "metrics": {"eval_loss": 0.412, "accuracy": 0.918},
                "drive_url": "https://drive.google.com/drive/folders/demo123",
                "notes": "Verified T4 run.",
            }
        ),
        encoding="utf-8",
    )

    rc = sync_main(["log-run", "--local-hub", str(hub_dir), "--file", str(run_json)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["logged"].startswith("_Runs/vision-lab/")
    runs = backend.list_runs("vision-lab", limit=5)
    assert len(runs) == 1
    assert runs[0]["metrics"]["accuracy"] == 0.918

    with pytest.raises(LintError):
        log_run_card(backend, {"project": "Vision Lab", "run_id": "bad", "metrics": {"flag": True}})


def test_should_create_notebook_source_dedup() -> None:
    existing = [
        {"displayName": "RA Architecture Overview"},
        {"displayName": "Phase 1 Summary"},
    ]
    assert should_create_notebook_source(existing, "ra architecture overview") is False
    assert should_create_notebook_source(existing, "  Phase 1 Summary  ") is False
    assert should_create_notebook_source(existing, "Phase 2 Roadmap") is True


def test_pull_include_inbox_routes_multi_vault_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_a = tmp_path / "VaultA"
    vault_b = tmp_path / "VaultB"
    (vault_a / "Alpha App").mkdir(parents=True)
    (vault_a / "_Handoff").mkdir(parents=True)
    (vault_b / "Beta App").mkdir(parents=True)

    reg_path = tmp_path / "projects.json"
    _write_registry(
        reg_path,
        {
            "alpha-app": {
                "project": "Alpha App",
                "tag": "AA",
                "repo": str(tmp_path / "alpha"),
                "vault": str(vault_a),
                "folder": str(vault_a / "Alpha App"),
            },
            "beta-app": {
                "project": "Beta App",
                "tag": "BB",
                "repo": str(tmp_path / "beta"),
                "vault": str(vault_b),
                "folder": str(vault_b / "Beta App"),
            },
        },
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_path))

    gcs = GCSBackend("hub-bucket", client=_FakeGCSClient())
    local_a = LocalFilesystemBackend(str(vault_a / "_Handoff"))
    mcp = create_server(gcs)

    _call_tool(
        mcp,
        "save_project_plan",
        {"project": "Alpha App", "title": "Plan A", "content": "# A\n", "status": "approved"},
    )
    _call_tool(
        mcp,
        "save_project_plan",
        {"project": "Beta App", "title": "Plan B", "content": "# B\n", "status": "approved"},
    )

    # Dry-run must NOT create VaultB/_Handoff/ on disk.
    dry = sync_gcs_to_local(gcs, local_a, status_filter="approved", include_inbox=True, dry_run=True)
    assert len(dry["inbox_auto_tagged"]) == 2
    assert not (vault_b / "_Handoff").exists()

    live = sync_gcs_to_local(gcs, local_a, status_filter="approved", include_inbox=True)
    assert len(live["inbox_auto_tagged"]) == 2
    assert (vault_a / "_Handoff" / "AA plan - plan-a.md").is_file()
    assert not (vault_a / "_Handoff" / "BB plan - plan-b.md").exists()
    assert (vault_b / "_Handoff" / "BB plan - plan-b.md").is_file()


def test_run_vault_doc_check_finds_sibling_venv_and_fails_closed_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ecosystem_hub_mcp import sync as sync_mod

    monkeypatch.setattr(sync_mod.shutil, "which", lambda _cmd: None)
    found = sync_mod._find_ecosystem_check_bin()
    assert found is not None and "ecosystem-check" in found

    monkeypatch.setattr(sync_mod, "_find_ecosystem_check_bin", lambda: None)
    code, msg = sync_mod.run_vault_doc_check(str(tmp_path), script_path="")
    assert code == 1
    assert "Doc check failed" in msg


def test_pull_include_inbox_doc_check_checks_all_touched_vaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from ecosystem_hub_mcp import sync as sync_mod

    vault_a = tmp_path / "VaultA"
    vault_b = tmp_path / "VaultB"
    (vault_a / "Alpha App").mkdir(parents=True)
    (vault_a / "_Handoff").mkdir(parents=True)
    (vault_b / "Beta App").mkdir(parents=True)

    reg_path = tmp_path / "projects.json"
    _write_registry(
        reg_path,
        {
            "alpha-app": {
                "project": "Alpha App",
                "tag": "AA",
                "repo": str(tmp_path / "alpha"),
                "vault": str(vault_a),
                "folder": str(vault_a / "Alpha App"),
            },
            "beta-app": {
                "project": "Beta App",
                "tag": "BB",
                "repo": str(tmp_path / "beta"),
                "vault": str(vault_b),
                "folder": str(vault_b / "Beta App"),
            },
        },
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_path))

    hub_dir = tmp_path / "hub"
    hub_backend = LocalFilesystemBackend(str(hub_dir))
    hub_backend.save_inbox_plan(
        "beta-app__plan-b.md",
        "---\nproject: Beta App\nproject_slug: beta-app\ntitle: Plan B\nstatus: approved\n---\n\n# Plan B\n",
    )

    checked_dirs: list[str] = []

    def fake_check(dest_dir: str, script_path: str = "") -> tuple[int, str]:
        checked_dirs.append(dest_dir)
        return (1, "NEEDS A LOOK") if dest_dir.endswith(str(vault_b / "_Handoff")) else (0, "OK")

    monkeypatch.setattr(sync_mod, "run_vault_doc_check", fake_check)

    rc = sync_main(
        [
            "pull",
            "--local-hub",
            str(hub_dir),
            "--dest",
            str(vault_a / "_Handoff"),
            "--status",
            "approved",
            "--include-inbox",
            "--doc-check",
        ]
    )
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert len(checked_dirs) == 2
    assert isinstance(out["doc_check"], dict)
    assert out["doc_check"][str((vault_b / "_Handoff").resolve())] == "NEEDS A LOOK"


@pytest.mark.parametrize("use_gcs", [False, True])
def test_save_snapshot_preserves_live_snapshot_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_gcs: bool
) -> None:
    if use_gcs:
        gcs_client = _FakeGCSClient()
        backend: GCSBackend | LocalFilesystemBackend = GCSBackend("hub-bucket", client=gcs_client)
    else:
        backend = LocalFilesystemBackend(str(tmp_path / "hub"))

    backend.save_snapshot("recipe-app", "# Initial Snapshot\n\nLive state.\n")

    if use_gcs:
        from test_handoff import _FakeBlob

        orig_upload = _FakeBlob.upload_from_string

        def boom(self_blob, data, content_type=None):
            if self_blob.name == "_Snapshots/recipe-app.md":
                raise RuntimeError("simulated upload error")
            return orig_upload(self_blob, data, content_type=content_type)

        monkeypatch.setattr(_FakeBlob, "upload_from_string", boom)
        with pytest.raises(RuntimeError, match="simulated upload error"):
            backend.save_snapshot("recipe-app", "# Broken Update\n")
    else:
        from ecosystem_hub_mcp import storage as storage_mod

        orig_write = storage_mod._atomic_write_text

        def fail_on_live(dest_path: str, content: str, prefix: str = ".handoff-") -> None:
            if prefix == ".snapshot-":
                raise OSError("simulated disk full")
            orig_write(dest_path, content, prefix=prefix)

        monkeypatch.setattr(storage_mod, "_atomic_write_text", fail_on_live)
        with pytest.raises(OSError, match="simulated disk full"):
            backend.save_snapshot("recipe-app", "# Broken Update\n")

    assert backend.read_snapshot("recipe-app") == "# Initial Snapshot\n\nLive state.\n"


def test_pull_dry_run_creates_zero_directories(tmp_path: Path, capsys) -> None:
    hub_dir = tmp_path / "hub"
    hub_backend = LocalFilesystemBackend(str(hub_dir))
    hub_backend.save_note("EX plan - demo.md", "---\nstatus: approved\n---\n\n# Demo\n")

    nonexistent_dest = tmp_path / "fresh_vault" / "_Handoff"
    assert not nonexistent_dest.exists()

    rc = sync_main(
        [
            "pull",
            "--local-hub",
            str(hub_dir),
            "--dest",
            str(nonexistent_dest),
            "--status",
            "approved",
            "--dry-run",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["synced"] == ["EX plan - demo.md"]
    assert not nonexistent_dest.exists()
    assert not nonexistent_dest.parent.exists()


def test_sync_ignores_unicode_line_separator_status_injection(tmp_path: Path) -> None:
    gcs = GCSBackend("hub-bucket", client=_FakeGCSClient())
    local = LocalFilesystemBackend(str(tmp_path / "_Handoff"))
    gcs.save_note(
        "EX plan - injected.md",
        "---\nstatus: draft\nsource: web\u2028status: approved\n---\n\n# Draft\n",
    )
    summary = sync_gcs_to_local(gcs, local, status_filter="approved")
    assert summary["synced"] == []
    assert summary["skipped_status"] == [{"filename": "EX plan - injected.md", "status": "draft"}]
