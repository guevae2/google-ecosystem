"""Unit and CLI tests for ecosystem-init and ecosystem-check."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from ecosystem_init.checker import check_vault_folder, main as checker_main
from ecosystem_init.cli import main as cli_main
from ecosystem_init.scaffolder import (
    CollisionError,
    EcosystemConfigError,
    init_project,
)


def _fixed_now() -> datetime:
    return datetime(2026, 12, 2, 16, 10, tzinfo=timezone(timedelta(hours=8)))


def test_init_project_creates_manifest_scaffold_and_passes_check(tmp_path: Path) -> None:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir()

    res = init_project(
        repo_dir=repo,
        project_name="Demo App",
        tag="DA",
        vault_root=vault,
        handoff_mode="1B",
        drive_handoff_folder="AGY-Handoff",
        hygiene_scheduler="none",
        now=_fixed_now(),
    )

    assert res.manifest_path == (repo / ".ecosystem.json").resolve()
    assert res.handoff_old_dir.is_dir()
    manifest = json.loads(res.manifest_path.read_text(encoding="utf-8"))
    assert manifest == {
        "schema_version": 1,
        "project_name": "Demo App",
        "tag": "DA",
        "vault_root": str(vault.resolve()),
        "vault_project_folder": "Demo App",
        "handoff_mode": "1B",
        "handoff_bucket": None,
        "drive_handoff_folder": "AGY-Handoff",
        "gcp_project_id": None,
        "notebook_id": None,
        "hygiene_scheduler": "none",
    }

    for sub in ("Work", "Diary", "Lessons", "Guides", "Decisions", "Templates", "old"):
        assert (res.vault_project_dir / sub).is_dir()

    assert (res.vault_project_dir / "Guides" / "DA guides index.md").is_file()
    assert (res.vault_project_dir / "Templates" / "DA template - guide.md").is_file()

    check = check_vault_folder(
        vault_root=vault,
        folder=res.vault_project_dir,
        master="Record - Demo App.md",
    )
    assert check.ok is True
    assert check.broken_links == 0
    assert check.missing_files == 0
    assert check.duplicate_names == 0
    assert check.model_names == 0
    assert check.key_like == 0


def test_collision_detection_blocks_partial_writes(tmp_path: Path) -> None:
    repo = tmp_path / "repo-a"
    repo.mkdir()
    vault = tmp_path / "Vault"
    other = vault / "Other Project"
    other.mkdir(parents=True)
    # Create an existing note whose stem collides with "<TAG> Start here.md" (case-insensitive)
    (other / "ab start here.md").write_text("# existing", encoding="utf-8")

    with pytest.raises(CollisionError):
        init_project(
            repo_dir=repo,
            project_name="Collision Test",
            tag="AB",
            vault_root=vault,
            now=_fixed_now(),
        )

    assert not (repo / ".ecosystem.json").exists()
    assert not (vault / "Collision Test").exists()


def test_validation_and_overwrite_protection(tmp_path: Path) -> None:
    repo = tmp_path / "repo-b"
    repo.mkdir()
    vault = tmp_path / "Vault"
    vault.mkdir()

    with pytest.raises(EcosystemConfigError):
        init_project(
            repo_dir=repo,
            project_name="Bad Tag",
            tag="TOO_LONG_TAG",
            vault_root=vault,
        )

    init_project(
        repo_dir=repo,
        project_name="Good App",
        tag="GA",
        vault_root=vault,
        now=_fixed_now(),
    )
    with pytest.raises(EcosystemConfigError):
        init_project(
            repo_dir=repo,
            project_name="Good App",
            tag="GA",
            vault_root=vault,
            now=_fixed_now(),
        )


def test_checker_catches_broken_links_secrets_and_model_words(tmp_path: Path) -> None:
    repo = tmp_path / "repo-c"
    repo.mkdir()
    vault = tmp_path / "Vault"
    vault.mkdir()

    res = init_project(
        repo_dir=repo,
        project_name="Check App",
        tag="CA",
        vault_root=vault,
        now=_fixed_now(),
    )

    bad_note = res.vault_project_dir / "Guides" / "CA guide - test.md"
    banned_word = "clau" + "de"
    fake_secret = "sk-" + ("A1b2C3d4" * 3)
    bad_note.write_text(
        f"# Bad\n[[Missing Note]]\nUsed {banned_word} with {fake_secret}\n",
        encoding="utf-8",
    )

    rc = checker_main(
        [
            "--vault",
            str(vault),
            "--folder",
            str(res.vault_project_dir),
            "--master",
            "Record - Check App.md",
        ]
    )
    assert rc == 1
    check = check_vault_folder(
        vault_root=vault,
        folder=res.vault_project_dir,
        master="Record - Check App.md",
    )
    assert check.ok is False
    assert check.broken_links == 1
    assert check.model_names == 1
    assert check.key_like == 1


def test_cli_init_and_check_round_trip(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "cli-repo"
    repo.mkdir()
    vault = tmp_path / "Vault"
    vault.mkdir()

    rc_init = cli_main(
        [
            "--repo",
            str(repo),
            "--project",
            "CLI App",
            "--tag",
            "CL",
            "--vault",
            str(vault),
            "--json",
        ]
    )
    assert rc_init == 0
    payload = json.loads(capsys.readouterr().out)
    assert Path(payload["manifest_path"]).is_file()

    rc_check = checker_main(
        [
            "--vault",
            str(vault),
            "--folder",
            payload["vault_project_dir"],
            "--master",
            "Record - CLI App.md",
            "--json",
        ]
    )
    assert rc_check == 0
    check_payload = json.loads(capsys.readouterr().out)
    assert check_payload["ok"] is True


def test_checker_catches_modern_secrets_case_duplicates_and_missing_prefix(tmp_path: Path) -> None:
    repo = tmp_path / "sec-repo"
    repo.mkdir()
    vault = tmp_path / "Vault"
    vault.mkdir()

    res = init_project(
        repo_dir=repo,
        project_name="Sec App",
        tag="SA",
        vault_root=vault,
        now=_fixed_now(),
    )

    guides = res.vault_project_dir / "Guides"
    sk_proj = "sk-" + "proj-" + ("A1b2C3d4" * 2)
    aiza_key = "AIza" + "SyDummyKeyForUnitTest1234567890ABCDE"
    gho_key = "gho_" + ("1234567890" * 2)
    gocspx_key = "GOCSPX-" + "AbCdEf1234567890_XyZ12345678"
    gh_pat = "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnop"

    percent_file = tmp_path / "100% pass test.txt"
    percent_file.write_text("ok\n", encoding="utf-8")

    (guides / "SA guide - auth.md").write_text(
        f"# Auth\n[percent link](file://{tmp_path}/100%25%20pass%20test.txt)\nTokens:\n- {sk_proj}\n- {aiza_key}\n- {gho_key}\n- {gocspx_key}\n- {gh_pat}\n",
        encoding="utf-8",
    )
    # Case-variant duplicate stem + note missing SA prefix
    (guides / "sa guide - Auth.md").write_text("# Duplicate stem\n", encoding="utf-8")
    (guides / "Unprefixed note.md").write_text("# Missing prefix\n", encoding="utf-8")

    check = check_vault_folder(
        vault_root=vault,
        folder=res.vault_project_dir,
        prefix="SA",
        master="Record - Sec App.md",
    )
    assert check.ok is False
    assert check.missing_files == 0
    assert check.key_like == 5
    assert check.duplicate_names == 1
    assert any("missing prefix 'SA '" in d for d in check.details)


def test_checker_catches_prefixed_env_secrets(tmp_path: Path) -> None:
    repo = tmp_path / "env-repo"
    repo.mkdir()
    vault = tmp_path / "Vault"
    vault.mkdir()

    res = init_project(
        repo_dir=repo,
        project_name="Env App",
        tag="EA",
        vault_root=vault,
        now=_fixed_now(),
    )
    env_note = res.vault_project_dir / "Guides" / "EA guide - env.md"
    env_note.write_text(
        "# Env Check\n"
        "OPENAI_API_KEY=testvalue123456\n"
        "DB_PASSWORD=supersecret123\n"
        "GOOGLE_ACCESS_TOKEN=abcdef12345678\n"
        "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI123\n"
        "_API_KEY=secretvalue123\n",
        encoding="utf-8",
    )
    check = check_vault_folder(
        vault_root=vault,
        folder=res.vault_project_dir,
        prefix="EA",
        master="Record - Env App.md",
    )
    assert check.ok is False
    assert check.key_like == 5
