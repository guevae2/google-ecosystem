"""Tests for Phase 2 project registry (`projects.json`), `--scan-repos`, and `--from-inbox`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ecosystem_init.checker import check_vault_folder
from ecosystem_init.cli import main as cli_main
from ecosystem_init.registry import (
    RegistryError,
    load_registry,
    register_existing_project,
    scan_repos_into_registry,
)
from ecosystem_init.scaffolder import CollisionError, EcosystemConfigError, init_from_inbox, init_project


def test_init_project_updates_registry_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reg_path = tmp_path / "config" / "projects.json"
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_path))

    repo = tmp_path / "recipe-app"
    vault = tmp_path / "Vault"
    repo.mkdir()
    vault.mkdir()

    res = init_project(
        repo_dir=repo,
        project_name="Recipe App",
        tag="RA",
        vault_root=vault,
    )
    assert res.registry_path == reg_path.resolve()
    data = load_registry(reg_path)
    assert data["projects"]["recipe-app"]["tag"] == "RA"
    assert data["projects"]["recipe-app"]["project"] == "Recipe App"
    assert data["projects"]["recipe-app"]["folder"] == str((vault / "Recipe App").resolve())


def test_scan_repos_rebuilds_registry_and_skips_venv(tmp_path: Path) -> None:
    workspace = tmp_path / "Dev"
    vault = tmp_path / "Vault"
    workspace.mkdir()
    vault.mkdir()

    reg_path = tmp_path / "rebuilt.json"
    repo_a = workspace / "alpha-app"
    repo_a.mkdir()
    init_project(repo_dir=repo_a, project_name="Alpha App", tag="AA", vault_root=vault, registry_path=tmp_path / "other.json")

    # Stash a bogus manifest inside .venv that MUST be pruned during scan.
    venv_dir = workspace / ".venv" / "fake"
    venv_dir.mkdir(parents=True)
    (venv_dir / ".ecosystem.json").write_text(
        json.dumps(
            {
                "project_name": "Should Ignore",
                "tag": "SI",
                "vault_root": str(vault),
                "vault_project_folder": "Should Ignore",
            }
        ),
        encoding="utf-8",
    )

    scan = scan_repos_into_registry(workspace, registry_path=reg_path)
    assert scan["registered"] == ["alpha-app"]
    rebuilt = load_registry(reg_path)
    assert list(rebuilt["projects"].keys()) == ["alpha-app"]


def test_scan_repos_blocks_traversal_and_slug_hijack(tmp_path: Path) -> None:
    workspace = tmp_path / "Dev"
    vault = tmp_path / "Vault"
    outside = tmp_path / "escaped-target"
    workspace.mkdir()
    vault.mkdir()
    outside.mkdir()

    # Valid project first registered in reg_path
    reg_path = tmp_path / "projects.json"
    repo_legit = workspace / "legit-app"
    repo_legit.mkdir()
    init_project(
        repo_dir=repo_legit,
        project_name="Legit App",
        tag="LA",
        vault_root=vault,
        registry_path=reg_path,
    )

    # 1. Malicious repo attempting path traversal out of vault_root
    repo_trav = workspace / "trav-app"
    repo_trav.mkdir()
    (repo_trav / ".ecosystem.json").write_text(
        json.dumps(
            {
                "project_name": "Trav App",
                "tag": "TA",
                "vault_root": str(vault),
                "vault_project_folder": "../../escaped-target",
            }
        ),
        encoding="utf-8",
    )

    # 2. Malicious repo attempting symlink escape out of vault_root
    symlink_dir = vault / "Symlink Escape"
    symlink_dir.symlink_to(outside)
    repo_sym = workspace / "sym-app"
    repo_sym.mkdir()
    (repo_sym / ".ecosystem.json").write_text(
        json.dumps(
            {
                "project_name": "Sym App",
                "tag": "SY",
                "vault_root": str(vault),
                "vault_project_folder": "Symlink Escape",
            }
        ),
        encoding="utf-8",
    )

    # 3. Cloned/untrusted repo attempting to hijack an existing slug ('legit-app')
    repo_hijack = workspace / "z-hijack-app"
    repo_hijack.mkdir()
    (vault / "Hijack Folder").mkdir()
    (repo_hijack / ".ecosystem.json").write_text(
        json.dumps(
            {
                "project_name": "Legit App",
                "tag": "HJ",
                "vault_root": str(vault),
                "vault_project_folder": "Hijack Folder",
            }
        ),
        encoding="utf-8",
    )

    scan = scan_repos_into_registry(workspace, registry_path=reg_path)
    assert scan["registered"] == ["legit-app"]
    assert len(scan["skipped"]) == 3
    reg = load_registry(reg_path)
    assert set(reg["projects"].keys()) == {"legit-app"}
    assert reg["projects"]["legit-app"]["repo"] == str(repo_legit.resolve())
    assert reg["projects"]["legit-app"]["tag"] == "LA"


def test_parse_inbox_plan_blocks_prefixed_env_and_unicode_fm_split(tmp_path: Path) -> None:
    from ecosystem_init.scaffolder import parse_inbox_plan_file

    bad_env = tmp_path / "proj__env.md"
    bad_env.write_text(
        "---\nproject: Env Proj\ntitle: Leak\nstatus: approved\n---\n\nOPENAI_API_KEY=testvalue123456\n",
        encoding="utf-8",
    )
    with pytest.raises(EcosystemConfigError, match="secret"):
        parse_inbox_plan_file(bad_env)

    unicode_fm = tmp_path / "proj__u2028.md"
    unicode_fm.write_text(
        "---\nproject: Real Proj\nsource: web\u2028project: Hijacked\ntitle: Clean\n---\n\n# Body\n",
        encoding="utf-8",
    )
    parsed = parse_inbox_plan_file(unicode_fm)
    assert parsed["project"] == "Real Proj"
    assert parsed["title"] == "Clean"


def test_from_inbox_scaffolds_promotes_plan_and_passes_check(
    tmp_path: Path, capsys
) -> None:
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir()
    inbox_file = tmp_path / "garden-tracker__seed-schedule.md"
    inbox_file.write_text(
        "---\n"
        "project: Garden Tracker\n"
        "project_slug: garden-tracker\n"
        "title: Seed schedule\n"
        "status: approved\n"
        "updated: 2026-12-02 21:00 +08:00\n"
        "source: web-planner\n"
        "---\n\n"
        "# Seed Schedule\n\n"
        "Plan drafted in web planner.\n",
        encoding="utf-8",
    )
    new_repo = tmp_path / "garden-tracker"

    rc = cli_main(
        [
            "--from-inbox",
            str(inbox_file),
            "--repo",
            str(new_repo),
            "--tag",
            "GT",
            "--vault",
            str(vault),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    promoted = Path(payload["promoted_plan"])
    assert promoted.name == "GT plan - seed-schedule.md"
    assert promoted.is_file()
    assert "Plan drafted in web planner." in promoted.read_text(encoding="utf-8")

    check = check_vault_folder(
        vault_root=vault,
        folder=Path(payload["init"]["vault_project_dir"]),
        master="Record - Garden Tracker.md",
    )
    assert check.ok is True


def test_from_inbox_aborts_on_vault_collision_before_any_write(tmp_path: Path) -> None:
    vault = tmp_path / "Obsidian Vault"
    other = vault / "Existing"
    other.mkdir(parents=True)
    # Existing note uses the exact stem that --from-inbox would create.
    (other / "GT plan - kickoff.md").write_text("# Taken\n", encoding="utf-8")

    inbox_file = tmp_path / "garden-tracker__kickoff.md"
    inbox_file.write_text(
        "---\nproject: Garden Tracker\ntitle: Kickoff\nstatus: approved\n---\n\n# Body\n",
        encoding="utf-8",
    )
    new_repo = tmp_path / "garden-tracker"

    with pytest.raises(CollisionError):
        init_from_inbox(
            inbox_file,
            repo_dir=new_repo,
            tag="GT",
            vault_root=vault,
        )

    assert not (new_repo / ".ecosystem.json").exists()
    assert not (vault / "Garden Tracker").exists()
    assert not (vault / "_Handoff" / "GT plan - kickoff.md").exists()


def test_from_inbox_rejects_secrets_model_words_and_oversize_before_writes(tmp_path: Path) -> None:
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir(parents=True)
    new_repo = tmp_path / "secret-proj"

    # 1. Secret token must be rejected before creating .ecosystem.json or vault dirs.
    fake_secret = "sk-" + "proj1234567890abcdef"
    secret_inbox = tmp_path / "secret-proj__leak.md"
    secret_inbox.write_text(
        f"---\nproject: Secret Proj\ntitle: Leak\nstatus: approved\n---\n\nToken: {fake_secret}\n",
        encoding="utf-8",
    )
    with pytest.raises(EcosystemConfigError, match="secret"):
        init_from_inbox(secret_inbox, repo_dir=new_repo, tag="SP", vault_root=vault)

    # 2. Banned AI model name in prose must be rejected (even though link URLs are allowed).
    model_inbox = tmp_path / "secret-proj__model.md"
    banned_word = "gem" + "ini"
    model_inbox.write_text(
        f"---\nproject: Secret Proj\ntitle: Model\nstatus: approved\n---\n\nAsk {banned_word} to review.\n",
        encoding="utf-8",
    )
    with pytest.raises(EcosystemConfigError, match="AI vendor/model word"):
        init_from_inbox(model_inbox, repo_dir=new_repo, tag="SP", vault_root=vault)

    # 3. Oversized content (> 204,800 bytes) must be rejected.
    huge_inbox = tmp_path / "secret-proj__huge.md"
    huge_inbox.write_text(
        "---\nproject: Secret Proj\ntitle: Huge\nstatus: approved\n---\n\n" + ("x" * (200 * 1024 + 50)),
        encoding="utf-8",
    )
    with pytest.raises(EcosystemConfigError, match="maximum size"):
        init_from_inbox(huge_inbox, repo_dir=new_repo, tag="SP", vault_root=vault)

    assert not (new_repo / ".ecosystem.json").exists()
    assert not (vault / "Secret Proj").exists()
    assert not (vault / "_Handoff").exists()

    # 4. Model name inside markdown link URL is allowed (matches vault_doc_check & linter rules).
    url_only_inbox = tmp_path / "secret-proj__url-ok.md"
    url_only_inbox.write_text(
        f"---\nproject: Secret Proj\ntitle: Url ok\nstatus: approved\n---\n\nSee [Notebook](https://{banned_word}.google.com/app) for details.\n",
        encoding="utf-8",
    )
    res = init_from_inbox(url_only_inbox, repo_dir=new_repo, tag="SP", vault_root=vault)
    assert Path(res["promoted_plan"]).name == "SP plan - url-ok.md"
    assert Path(res["promoted_plan"]).is_file()


def test_register_only_with_aliases_zero_writes_to_repo_or_vault(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "example-quant-repo"
    repo.mkdir()
    live_script = repo / "bench.py"
    live_script.write_text("print('live')\n", encoding="utf-8")

    vault = tmp_path / "Obsidian Vault"
    proj_dir = vault / "Example Inference Engineering"
    proj_dir.mkdir(parents=True)
    live_note = proj_dir / "IE 00 Start here.md"
    live_note.write_text("# IE 00 Start here\n", encoding="utf-8")

    reg_path = tmp_path / "config" / "projects.json"

    rc = cli_main(
        [
            "--register-only",
            "--repo",
            str(repo),
            "--project",
            "example-quant-repo (Example Inference Engineering)",
            "--alias",
            "example-quant-repo",
            "--alias",
            "Example Inference Engineering",
            "--tag",
            "IE",
            "--vault",
            str(vault),
            "--vault-folder",
            "Example Inference Engineering",
            "--notebook-id",
            "nb-demo-123",
            "--registry",
            str(reg_path),
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["registered_slugs"] == [
        "example-quant-repo-example-inference-engineering",
        "example-quant-repo",
        "example-inference-engineering",
    ]
    assert out["tag"] == "IE"
    assert out["notebook_id"] == "nb-demo-123"

    reg = load_registry(reg_path)
    canonical = "example-quant-repo-example-inference-engineering"
    assert set(reg["projects"].keys()) == set(out["registered_slugs"])
    assert "alias_of" not in reg["projects"][canonical]
    for slug in out["registered_slugs"]:
        assert reg["projects"][slug]["folder"] == str(proj_dir.resolve())
        if slug != canonical:
            assert reg["projects"][slug]["alias_of"] == canonical

    # Strictly zero files created or modified inside repo or vault.
    assert sorted(p.name for p in repo.iterdir()) == ["bench.py"]
    assert sorted(p.name for p in vault.iterdir()) == ["Example Inference Engineering"]
    assert sorted(p.name for p in proj_dir.iterdir()) == ["IE 00 Start here.md"]

    # Traversal / missing dirs must fail closed with zero registry writes.
    empty_reg = tmp_path / "config" / "should_not_exist.json"
    bad_rc = cli_main(
        [
            "--register-only",
            "--repo",
            str(repo),
            "--project",
            "Bad Vault",
            "--tag",
            "IE",
            "--vault",
            str(vault),
            "--vault-folder",
            "../escape",
            "--registry",
            str(empty_reg),
        ]
    )
    assert bad_rc == 2
    assert not empty_reg.exists()

    rc_missing = cli_main(
        [
            "--register-only",
            "--repo",
            str(tmp_path / "missing-repo"),
            "--project",
            "Missing",
            "--tag",
            "IE",
            "--vault",
            str(vault),
            "--registry",
            str(empty_reg),
        ]
    )
    assert rc_missing == 2
    assert not empty_reg.exists()


def test_cli_rejects_conflicting_modes_and_orphan_alias(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    vault = tmp_path / "Vault"
    repo.mkdir()
    (vault / "Existing").mkdir(parents=True)

    with pytest.raises(SystemExit) as exc1:
        cli_main(
            [
                "--register-only",
                "--from-inbox",
                str(tmp_path / "plan.md"),
                "--repo",
                str(repo),
                "--project",
                "Existing",
                "--tag",
                "EX",
                "--vault",
                str(vault),
            ]
        )
    assert exc1.value.code == 2

    with pytest.raises(SystemExit) as exc2:
        cli_main(
            [
                "--register-only",
                "--scan-repos",
                str(tmp_path),
            ]
        )
    assert exc2.value.code == 2

    with pytest.raises(SystemExit) as exc3:
        cli_main(
            [
                "--repo",
                str(repo),
                "--project",
                "Existing",
                "--alias",
                "Alt Name",
                "--tag",
                "EX",
                "--vault",
                str(vault),
            ]
        )
    assert exc3.value.code == 2


def test_github_and_hf_handoff_modes_with_hub_repo(tmp_path: Path, capsys) -> None:
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir()
    new_repo = tmp_path / "new-gh-repo"
    reg_path = tmp_path / "config" / "projects.json"

    rc_init = cli_main(
        [
            "--repo",
            str(new_repo),
            "--project",
            "GitHub Hub Demo",
            "--tag",
            "GH",
            "--vault",
            str(vault),
            "--handoff-mode",
            "1A-github",
            "--hub-repo",
            "octo/agy-handoff-hub",
            "--registry",
            str(reg_path),
            "--json",
        ]
    )
    assert rc_init == 0
    capsys.readouterr()

    manifest = json.loads((new_repo / ".ecosystem.json").read_text(encoding="utf-8"))
    assert manifest["handoff_mode"] == "1A-github"
    assert manifest["hub_repo"] == "octo/agy-handoff-hub"

    reg = load_registry(reg_path)
    assert reg["projects"]["github-hub-demo"]["handoff_mode"] == "1A-github"
    assert reg["projects"]["github-hub-demo"]["hub_repo"] == "octo/agy-handoff-hub"

    # Existing repo with --register-only and 1A-hf
    live_repo = tmp_path / "live-hf-repo"
    live_repo.mkdir()
    live_vault_dir = vault / "Live HF Folder"
    live_vault_dir.mkdir()
    rc_reg = cli_main(
        [
            "--register-only",
            "--repo",
            str(live_repo),
            "--project",
            "Live HF Project",
            "--tag",
            "HF",
            "--vault",
            str(vault),
            "--vault-folder",
            "Live HF Folder",
            "--handoff-mode",
            "1A-hf",
            "--hub-repo",
            "researcher/agy-handoff-hub",
            "--registry",
            str(reg_path),
            "--json",
        ]
    )
    assert rc_reg == 0
    out_reg = json.loads(capsys.readouterr().out)
    assert out_reg["handoff_mode"] == "1A-hf"
    assert out_reg["hub_repo"] == "researcher/agy-handoff-hub"

    # Reject path traversal in --hub-repo
    rc_bad = cli_main(
        [
            "--repo",
            str(tmp_path / "bad-hub"),
            "--project",
            "Bad Hub",
            "--tag",
            "BH",
            "--vault",
            str(vault),
            "--handoff-mode",
            "1A-github",
            "--hub-repo",
            "../evil",
            "--registry",
            str(reg_path),
        ]
    )
    assert rc_bad == 2


def test_init_and_registry_reject_model_words_secrets_line_seps_and_mismatched_hub_repo(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir()
    reg_path = tmp_path / "config" / "projects.json"

    banned_word = "clau" + "de"
    fake_sk = "sk-" + "proj1234567890abcdef"
    fake_ghp = "ghp_" + "1234567890abcdefghij1234"

    # 1. project_name & hub_repo safety checks on init_project
    for bad_proj in (f"{banned_word} Helper", f"App {fake_sk}", "Line\u2028Break"):
        with pytest.raises(EcosystemConfigError):
            init_project(
                repo_dir=tmp_path / "bad-proj-repo",
                project_name=bad_proj,
                tag="BP",
                vault_root=vault,
                registry_path=reg_path,
            )

    for bad_hub in (f"org/{banned_word}-hub", f"org/{fake_ghp}", "org/repo\u2028x"):
        with pytest.raises(EcosystemConfigError):
            init_project(
                repo_dir=tmp_path / "bad-hub-repo",
                project_name="Clean Proj",
                tag="CP",
                vault_root=vault,
                handoff_mode="1A-github",
                hub_repo=bad_hub,
                registry_path=reg_path,
            )

    # 2. Cross-validation: 1A-github/1A-hf require hub_repo; other modes forbid hub_repo
    for git_mode in ("1A-github", "1A-hf"):
        with pytest.raises(EcosystemConfigError):
            init_project(
                repo_dir=tmp_path / f"missing-hub-{git_mode}",
                project_name="Missing Hub",
                tag="MH",
                vault_root=vault,
                handoff_mode=git_mode,
                registry_path=reg_path,
            )
    with pytest.raises(EcosystemConfigError):
        init_project(
            repo_dir=tmp_path / "extra-hub-1b",
            project_name="Extra Hub",
            tag="EH",
            vault_root=vault,
            handoff_mode="1B",
            hub_repo="octo/agy-handoff-hub",
            registry_path=reg_path,
        )

    # 3. CLI --register-only enforces same handoff_mode / hub_repo / safety rules
    live_repo = tmp_path / "live-repo"
    live_repo.mkdir()
    live_vault = vault / "Live Proj"
    live_vault.mkdir()

    assert (
        cli_main(
            [
                "--register-only",
                "--repo",
                str(live_repo),
                "--project",
                "Live Proj",
                "--tag",
                "LP",
                "--vault",
                str(vault),
                "--hub-repo",
                "octo/agy-handoff-hub",
                "--registry",
                str(reg_path),
            ]
        )
        == 2
    )
    assert (
        cli_main(
            [
                "--register-only",
                "--repo",
                str(live_repo),
                "--project",
                "Live Proj",
                "--tag",
                "LP",
                "--vault",
                str(vault),
                "--handoff-mode",
                "1A-hf",
                "--registry",
                str(reg_path),
            ]
        )
        == 2
    )

    with pytest.raises(RegistryError):
        register_existing_project(
            project_name=f"{banned_word} Existing",
            tag="LP",
            repo_dir=live_repo,
            vault_root=vault,
            vault_project_folder="Live Proj",
            registry_path=reg_path,
        )
    with pytest.raises(RegistryError):
        register_existing_project(
            project_name="Live Proj",
            tag="LP",
            repo_dir=live_repo,
            vault_root=vault,
            handoff_mode="invalid-mode",
            registry_path=reg_path,
        )

    # 4. scan_repos_into_registry skips manifests with invalid mode / missing hub_repo
    scan_root = tmp_path / "ScanWorkspace"
    bad_scan_repo = scan_root / "bad-manifest-repo"
    bad_scan_repo.mkdir(parents=True)
    (vault / "Bad Scan").mkdir()
    (bad_scan_repo / ".ecosystem.json").write_text(
        json.dumps(
            {
                "project_name": "Bad Scan",
                "tag": "BS",
                "vault_root": str(vault),
                "vault_project_folder": "Bad Scan",
                "handoff_mode": "1A-github",
            }
        ),
        encoding="utf-8",
    )
    scan_res = scan_repos_into_registry(scan_root, registry_path=reg_path)
    assert scan_res["registered"] == []
    assert len(scan_res["skipped"]) == 1
    assert "hub_repo is required" in scan_res["skipped"][0]["reason"]


def test_init_project_rejects_symlink_escape_and_regular_file_vault_folder(tmp_path: Path) -> None:
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir()
    outside = tmp_path / "outside-target"
    outside.mkdir()
    reg_path = tmp_path / "config" / "projects.json"

    symlink_folder = vault / "Symlink Escape"
    symlink_folder.symlink_to(outside)
    repo_sym = tmp_path / "repo-sym"
    with pytest.raises(EcosystemConfigError, match="escapes vault root"):
        init_project(
            repo_dir=repo_sym,
            project_name="Sym App",
            tag="SY",
            vault_root=vault,
            vault_project_folder="Symlink Escape",
            force=True,
            registry_path=reg_path,
        )
    assert list(outside.iterdir()) == []
    assert not (repo_sym / ".ecosystem.json").exists()

    file_folder = vault / "Regular File"
    file_folder.write_text("not a directory\n", encoding="utf-8")
    repo_file = tmp_path / "repo-file"
    with pytest.raises(EcosystemConfigError, match="not a directory"):
        init_project(
            repo_dir=repo_file,
            project_name="File App",
            tag="FA",
            vault_root=vault,
            vault_project_folder="Regular File",
            force=True,
            registry_path=reg_path,
        )
    assert not (repo_file / ".ecosystem.json").exists()


def test_upsert_project_entry_roundtrips_mode3_fields(tmp_path: Path) -> None:
    from ecosystem_init.registry import RegistryError, load_registry, upsert_project_entry

    repo = tmp_path / "mode3-app"
    repo.mkdir()
    reg_path = tmp_path / "config" / "projects.json"

    upsert_project_entry(
        project_name="Mode3 App",
        tag="MA",
        repo_dir=repo,
        obsidian_enabled=False,
        handoff_dir=repo / ".handoff",
        handoff_mode="1A-github",
        hub_repo="owner/hub",
        execution_mode="auto_branch",
        base_branch="main",
        runner_profile="custom_cli",
        custom_runner_argv=["python3", "runner.py", "{plan_path}"],
        test_command=["pytest", "-q"],
        build_timeout_seconds=900,
        registry_path=reg_path,
    )
    loaded = load_registry(reg_path)["projects"]["mode3-app"]
    assert loaded["execution_mode"] == "auto_branch"
    assert loaded["base_branch"] == "main"
    assert loaded["runner_profile"] == "custom_cli"
    assert loaded["custom_runner_argv"] == ["python3", "runner.py", "{plan_path}"]
    assert loaded["test_command"] == ["pytest", "-q"]
    assert loaded["build_timeout_seconds"] == 900

    with pytest.raises(RegistryError, match="execution_mode"):
        upsert_project_entry(
            project_name="Mode3 App",
            tag="MA",
            repo_dir=repo,
            obsidian_enabled=False,
            handoff_dir=repo / ".handoff",
            execution_mode="invalid_mode",
            registry_path=reg_path,
        )
