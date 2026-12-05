"""Tests for cross-platform scripts/install.py skill linking, upgrade safety, and MCP snippet."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys

import pytest


def _load_install_module():
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "install.py"
    spec = importlib.util.spec_from_file_location("install_script", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["install_script"] = module
    spec.loader.exec_module(module)
    return module


def test_install_dry_run_makes_zero_changes_and_prints_snippet(tmp_path: Path, capsys) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "skills"

    rc = install.main(
        [
            "--dry-run",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
        ]
    )
    assert rc == 0
    assert not skills_dir.exists()

    out = capsys.readouterr().out
    assert "Skill ecosystem-loop: symlink" in out
    assert "notebook-mcp-proxy" in out
    assert "<YOUR_GCP_PROJECT_ID>" in out
    assert "ecosystem-planner" in out


def test_install_replaces_existing_real_dir_without_nesting_and_preserves_other_skills(
    tmp_path: Path,
) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "skills"

    # Pre-populate a legacy real copied directory + an unrelated user skill.
    old_sync = skills_dir / "handoff-sync"
    old_sync.mkdir(parents=True)
    (old_sync / "SKILL.md").write_text("# stale copy\n", encoding="utf-8")

    unrelated = skills_dir / "my-custom-skill"
    unrelated.mkdir(parents=True)
    (unrelated / "SKILL.md").write_text("# keep me\n", encoding="utf-8")

    rc = install.main(
        [
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
        ]
    )
    assert rc == 0

    expected_managed = {"ecosystem-init", "ecosystem-loop", "handoff-hygiene", "handoff-sync"}
    for name in expected_managed:
        dst = skills_dir / name
        assert dst.is_symlink()
        assert dst.resolve() == (repo_root / "skills" / name).resolve()
        # Ensure POSIX ln -sfn nested-directory bug never happened.
        assert not (dst / name).exists()

    # Must NEVER install web-skills/ecosystem-planner into Antigravity's skills directory.
    assert not (skills_dir / "ecosystem-planner").exists()
    # Unrelated custom skills stay completely untouched.
    assert (unrelated / "SKILL.md").read_text(encoding="utf-8") == "# keep me\n"


def test_install_copy_mode_copies_managed_skills_cleanly(tmp_path: Path) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "copied-skills"

    rc = install.main(
        [
            "--copy",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
        ]
    )
    assert rc == 0

    for name in ("ecosystem-init", "ecosystem-loop", "handoff-hygiene", "handoff-sync"):
        dst = skills_dir / name
        assert dst.is_dir() and not dst.is_symlink()
        assert (dst / "SKILL.md").read_text(encoding="utf-8") == (
            repo_root / "skills" / name / "SKILL.md"
        ).read_text(encoding="utf-8")


def test_install_auto_handoff_defaults_to_none_and_supports_opt_in_mode1(
    tmp_path: Path, capsys
) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "skills-default"

    rc_default = install.main(
        [
            "--dry-run",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
        ]
    )
    assert rc_default == 0
    out_default = capsys.readouterr().out
    assert "Auto-Handoff (mode" not in out_default

    rc_mode1 = install.main(
        [
            "--dry-run",
            "--skip-sync",
            "--auto-handoff",
            "mode1",
            "--schedule-target",
            "systemd",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(tmp_path / "skills-mode1"),
        ]
    )
    assert rc_mode1 == 0
    out_mode1 = capsys.readouterr().out
    assert "Auto-Handoff (mode1, wake=none)" in out_mode1
    assert "--frozen --python 3.12 handoff-sync render-schedule --target systemd --wake none" in out_mode1
    assert not (skills_dir / "ecosystem-planner").exists()


def test_install_rejects_self_target_skills_dir(tmp_path: Path) -> None:
    install = _load_install_module()
    fake_repo = tmp_path / "repo"
    source_skill = fake_repo / "skills" / "ecosystem-loop"
    source_skill.mkdir(parents=True)
    (source_skill / "SKILL.md").write_text("# Keep intact\n", encoding="utf-8")

    for extra_flag in ([], ["--copy"]):
        rc = install.main(
            [
                "--skip-sync",
                *extra_flag,
                "--repo-root",
                str(fake_repo),
                "--skills-dir",
                str(fake_repo / "skills"),
            ]
        )
        assert rc == 2
        assert (source_skill / "SKILL.md").read_text(encoding="utf-8") == "# Keep intact\n"


def test_install_falls_back_to_copy_when_symlink_raises_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "win-skills"

    def _deny_symlink(*_args, **_kwargs) -> None:
        raise OSError("Symlink privilege not held")

    monkeypatch.setattr(os, "symlink", _deny_symlink)

    rc = install.main(
        [
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
        ]
    )
    assert rc == 0
    for name in ("ecosystem-init", "ecosystem-loop", "handoff-hygiene", "handoff-sync"):
        dst = skills_dir / name
        assert dst.is_dir() and not dst.is_symlink()
        assert (dst / "SKILL.md").read_text(encoding="utf-8") == (
            repo_root / "skills" / name / "SKILL.md"
        ).read_text(encoding="utf-8")


def test_install_auto_handoff_defaults_to_none_and_supports_opt_in_mode1(
    tmp_path: Path, capsys
) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "skills-default"

    rc_default = install.main(
        [
            "--dry-run",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
        ]
    )
    assert rc_default == 0
    out_default = capsys.readouterr().out
    assert "Auto-Handoff (mode" not in out_default

    rc_mode1 = install.main(
        [
            "--dry-run",
            "--skip-sync",
            "--auto-handoff",
            "mode1",
            "--schedule-target",
            "systemd",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(tmp_path / "skills-mode1"),
        ]
    )
    assert rc_mode1 == 0
    out_mode1 = capsys.readouterr().out
    assert "Auto-Handoff (mode1, wake=none)" in out_mode1
    assert "--target systemd --wake none" in out_mode1


def test_install_plugin_symlink_copy_and_self_target_guard(tmp_path: Path) -> None:
    install = _load_install_module()
    repo_root = Path(__file__).resolve().parents[2]
    skills_dir = tmp_path / "skills"
    plugins_dir = tmp_path / "plugins"

    rc_dry = install.main(
        [
            "--plugin",
            "--dry-run",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
            "--plugins-dir",
            str(plugins_dir),
        ]
    )
    assert rc_dry == 0
    assert not plugins_dir.exists()

    rc_sym = install.main(
        [
            "--plugin",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(skills_dir),
            "--plugins-dir",
            str(plugins_dir),
        ]
    )
    assert rc_sym == 0
    installed = plugins_dir / "google-ecosystem"
    assert installed.is_symlink()
    assert installed.resolve() == (repo_root / "plugin" / "google-ecosystem").resolve()

    copy_plugins = tmp_path / "plugins-copy"
    rc_copy = install.main(
        [
            "--plugin",
            "--copy",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(tmp_path / "skills-copy"),
            "--plugins-dir",
            str(copy_plugins),
        ]
    )
    assert rc_copy == 0
    copied = copy_plugins / "google-ecosystem"
    assert copied.is_dir() and not copied.is_symlink()
    assert (copied / ".source_repo").read_text(encoding="utf-8").strip() == str(repo_root.resolve())

    rc_self = install.main(
        [
            "--plugin",
            "--skip-sync",
            "--repo-root",
            str(repo_root),
            "--skills-dir",
            str(tmp_path / "skills-self"),
            "--plugins-dir",
            str(repo_root / "plugin"),
        ]
    )
    assert rc_self == 2
