"""Phase 2 tests for optional-Obsidian mode, tag derivation, plain-folder checking, and code-span wikilink fix."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import pytest

from ecosystem_init.checker import check_plain_handoff_dir, check_vault_folder, main as checker_main
from ecosystem_init.cli import main as init_cli_main
from ecosystem_init.hygiene import main as hygiene_cli_main, run_handoff_hygiene
from ecosystem_init.registry import derive_project_tag, load_registry, register_existing_project, scan_repos_into_registry
from ecosystem_init.scaffolder import init_from_inbox, init_project


@pytest.mark.parametrize(
    ("project_name", "expected_tag"),
    [
        ("My Sample App", "MSA"),
        ("Google AI Ecosystem Tool", "GAET"),
        ("Singleword", "SIN"),
        ("Go", "GO"),
        ("X", "XP"),
        ("123-45", "PR"),
    ],
)
def test_derive_project_tag_cases(project_name: str, expected_tag: str) -> None:
    assert derive_project_tag(project_name) == expected_tag


def test_no_obsidian_init_creates_plain_handoff_and_manifest(tmp_path: Path) -> None:
    repo = tmp_path / "sample-app"
    repo.mkdir()
    reg_path = tmp_path / "projects.json"

    res = init_project(
        repo_dir=repo,
        project_name="My Sample App",
        no_obsidian=True,
        handoff_mode="1A-github",
        hub_repo="octo/agy-handoff-hub",
        registry_path=reg_path,
    )

    assert res.obsidian_enabled is False
    assert res.vault_project_dir is None
    assert res.handoff_dir == (repo / ".handoff").resolve()
    assert res.handoff_old_dir == (repo / ".handoff" / "old").resolve()
    assert res.handoff_old_dir.is_dir()
    assert res.created_files == (repo / ".ecosystem.json",)

    manifest = json.loads((repo / ".ecosystem.json").read_text(encoding="utf-8"))
    assert manifest["tag"] == "MSA"
    assert manifest["obsidian_enabled"] is False
    assert manifest["vault_root"] is None
    assert manifest["vault_project_folder"] is None
    assert manifest["handoff_dir"] == str((repo / ".handoff").resolve())

    reg = load_registry(reg_path)["projects"]["my-sample-app"]
    assert reg["obsidian_enabled"] is False
    assert reg["vault"] is None
    assert reg["folder"] is None
    assert reg["handoff_dir"] == str((repo / ".handoff").resolve())

    # Custom relative --handoff-dir resolves inside repo.
    repo2 = tmp_path / "custom-dir-app"
    repo2.mkdir()
    rc = init_cli_main(
        [
            "--repo",
            str(repo2),
            "--project",
            "Custom App",
            "--no-obsidian",
            "--handoff-dir",
            "docs/handoffs",
            "--registry",
            str(reg_path),
            "--json",
        ]
    )
    assert rc == 0
    assert (repo2 / "docs" / "handoffs" / "old").is_dir()


def test_no_obsidian_rejects_vault_flags_in_cli(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(SystemExit) as exc:
        init_cli_main(["--repo", str(repo), "--project", "App", "--no-obsidian", "--vault", str(tmp_path)])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc2:
        init_cli_main(["--repo", str(repo), "--project", "App", "--handoff-dir", str(tmp_path / "x")])
    assert exc2.value.code == 2


def test_register_only_no_obsidian_zero_touch(tmp_path: Path) -> None:
    repo = tmp_path / "live-repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Live\n", encoding="utf-8")
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    reg_path = tmp_path / "projects.json"

    res = register_existing_project(
        project_name="Live Service",
        repo_dir=repo,
        no_obsidian=True,
        aliases=["Live Service Alias"],
        handoff_mode="1A-github",
        hub_repo="octo/agy-handoff-hub",
        registry_path=reg_path,
    )
    after = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    assert before == after
    assert res["obsidian_enabled"] is False
    assert res["tag"] == "LS"
    assert res["vault"] is None
    assert res["handoff_dir"] == str((repo / ".handoff").resolve())

    reg = load_registry(reg_path)["projects"]
    assert reg["live-service"]["obsidian_enabled"] is False
    assert reg["live-service-alias"]["alias_of"] == "live-service"


def test_from_inbox_no_obsidian_promotes_and_archives(tmp_path: Path) -> None:
    repo = tmp_path / "inbox-app"
    repo.mkdir()
    reg_path = tmp_path / "projects.json"
    inbox1 = tmp_path / "inbox-v1.md"
    inbox1.write_text(
        "---\nproject: New CLI Tool\ntitle: Add Auth Flow\nstatus: approved\n---\n\n# V1\n",
        encoding="utf-8",
    )
    boot1 = init_from_inbox(
        inbox1,
        repo_dir=repo,
        no_obsidian=True,
        registry_path=reg_path,
    )
    promoted = Path(boot1["promoted_plan"])
    assert promoted == (repo / ".handoff" / "NCT plan - add-auth-flow.md").resolve()
    assert promoted.is_file()
    assert boot1["archived_previous"] is None

    # Re-running with --force and changed inbox archives previous copy to .handoff/old/.
    inbox2 = tmp_path / "inbox-v2.md"
    inbox2.write_text(
        "---\nproject: New CLI Tool\ntitle: Add Auth Flow\nstatus: approved\n---\n\n# V2\n",
        encoding="utf-8",
    )
    boot2 = init_from_inbox(
        inbox2,
        repo_dir=repo,
        no_obsidian=True,
        force=True,
        registry_path=reg_path,
    )
    assert boot2["archived_previous"].startswith("old/")
    assert list((repo / ".handoff" / "old").glob("NCT plan - add-auth-flow*.md"))


def test_scan_repos_mixed_obsidian_and_no_obsidian(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    vault = tmp_path / "vault"
    vault.mkdir()
    repo_obs = workspace / "obs-proj"
    repo_plain = workspace / "plain-proj"
    repo_obs.mkdir(parents=True)
    repo_plain.mkdir(parents=True)

    init_project(repo_dir=repo_obs, project_name="Obs Proj", tag="OP", vault_root=vault)
    init_project(repo_dir=repo_plain, project_name="Plain Proj", no_obsidian=True)

    reg2 = tmp_path / "rescanned.json"
    scan_res = scan_repos_into_registry(workspace, registry_path=reg2)
    assert scan_res["skipped"] == []
    assert scan_res["registered"] == ["obs-proj", "plain-proj"]
    data = load_registry(reg2)["projects"]
    assert data["obs-proj"]["obsidian_enabled"] is True
    assert data["plain-proj"]["obsidian_enabled"] is False
    assert data["plain-proj"]["vault"] is None
    assert data["plain-proj"]["handoff_dir"] == str((repo_plain / ".handoff").resolve())


def test_plain_folder_check_valid_and_failures(tmp_path: Path) -> None:
    handoff = tmp_path / ".handoff"
    handoff.mkdir()
    sample = tmp_path / "code.py"
    sample.write_text("line1\nline2\n", encoding="utf-8")

    # Valid note without wikilinks or Record - *.md passes via helper and CLI.
    note = handoff / "MSA plan - clean-20261204-1900.md"
    note.write_text(
        f"---\nstatus: approved\n---\n\nSee [code.py:2](file://{sample.as_posix()}).\nLiteral `[[wikilink]]` syntax.\n",
        encoding="utf-8",
    )
    assert check_plain_handoff_dir(folder=handoff).ok is True
    assert checker_main(["--plain-folder", str(handoff), "--json"]) == 0

    # Bad prefix fails.
    bad_prefix = handoff / "untagged-plan.md"
    bad_prefix.write_text("# Untapped\n", encoding="utf-8")
    res_bad_prefix = check_plain_handoff_dir(folder=handoff)
    assert res_bad_prefix.ok is False
    assert any("missing '<TAG> ' prefix" in d for d in res_bad_prefix.details)
    bad_prefix.unlink()

    # Concatenated secret fails.
    secret_note = handoff / "MSA plan - leaked.md"
    secret_note.write_text("Token: " + "sk-" + "TestPlainFolderSecret123456\n", encoding="utf-8")
    res_secret = check_plain_handoff_dir(folder=handoff)
    assert res_secret.ok is False
    assert res_secret.key_like == 1
    secret_note.unlink()

    # Oversize note (> 200 KiB) fails.
    huge_note = handoff / "MSA plan - huge.md"
    huge_note.write_text("# Big\n" + ("a" * (200 * 1024 + 5)), encoding="utf-8")
    res_huge = check_plain_handoff_dir(folder=handoff)
    assert res_huge.ok is False
    assert any("exceeds maximum size" in d for d in res_huge.details)
    huge_note.unlink()

    # Line past end fails.
    bad_line = handoff / "MSA plan - line.md"
    bad_line.write_text(f"[code.py:99](file://{sample.as_posix()})\n", encoding="utf-8")
    res_line = check_plain_handoff_dir(folder=handoff)
    assert res_line.ok is False
    assert res_line.lines_past_end == 1


def test_code_span_and_fenced_wikilink_ignored_in_vault_check(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    folder = vault / "_Handoff"
    folder.mkdir(parents=True)
    plan = folder / "GE plan - syntax-test.md"
    plan.write_text(
        "# Plan\n\n"
        "Inline code example ``[[wikilink]]`` and `[[wikilinks]]` must not trip checker.\n\n"
        "```markdown\n"
        "See [[fenced-example]] inside code block.\n"
        "```\n",
        encoding="utf-8",
    )
    res_ok = check_vault_folder(vault_root=vault, folder=folder)
    assert res_ok.ok is True
    assert res_ok.broken_links == 0

    # Real broken wikilink in prose MUST still fail; secret inside code block MUST still fail.
    bad_prose = folder / "GE plan - real-broken.md"
    bad_prose.write_text(
        "Real missing [[Actual Missing Target]] in prose.\n\n"
        "```\n" + "sk-" + "TestSecretInsideCodeBlock12345\n```\n",
        encoding="utf-8",
    )
    res_fail = check_vault_folder(vault_root=vault, folder=folder)
    assert res_fail.ok is False
    assert res_fail.broken_links == 1
    assert res_fail.key_like == 1


def test_plain_hygiene_archives_implemented_to_old_zero_deletes(tmp_path: Path) -> None:
    handoff = tmp_path / ".handoff"
    handoff.mkdir()
    old_impl = handoff / "MSA plan - shipped.md"
    old_impl.write_text(
        "---\nstatus: implemented\nupdated: 2026-10-01 09:00 +00:00\n---\n\n# Shipped\n",
        encoding="utf-8",
    )
    recent_draft = handoff / "MSA plan - active.md"
    recent_draft.write_text(
        "---\nstatus: approved\nupdated: 2026-12-03 09:00 +00:00\n---\n\n# Active\n",
        encoding="utf-8",
    )

    rep = run_handoff_hygiene(
        handoff_dir=handoff,
        plain_check=True,
        now=datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc),
    )
    assert rep.ok is True
    assert len(rep.archived) == 1
    assert not old_impl.exists()
    assert (handoff / "old" / "MSA plan - shipped.md").is_file()
    assert recent_draft.is_file()
    assert rep.doc_check is not None
    assert rep.doc_check.master_status == "plain-folder mode"

    # CLI flag smoke check
    assert hygiene_cli_main(["--handoff-dir", str(handoff), "--plain-check", "--dry-run", "--json"]) == 0
