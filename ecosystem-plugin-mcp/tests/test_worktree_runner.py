"""Tests for Phase M3 isolated git worktree builder, 4-check pre-push gate, Draft PR, and post-merge refresh."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from ecosystem_plugin_mcp.state import DispatchLedger, StateValidationError
from ecosystem_plugin_mcp.worktree_runner import (
    BuildJobStore,
    WorktreeBuildError,
    refresh_merged_prs,
    run_mode3_build,
    validate_runner_argv,
)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=str(repo_dir), check=True)
    (repo_dir / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo_dir), check=True, capture_output=True)


def _write_plan(handoff_dir: Path, name: str = "ALP plan - feature-20261206-0800.md", body_id: str = "1") -> Path:
    handoff_dir.mkdir(parents=True, exist_ok=True)
    p = handoff_dir / name
    p.write_text(
        f"---\nproject_slug: alpha\ntitle: Add multiply ({body_id})\nstatus: approved\n---\n\n# Goal\nAdd multiply {body_id}.\n",
        encoding="utf-8",
    )
    return p


def test_validate_runner_argv_rejects_raw_shells_and_builds_agy_flags(tmp_path: Path) -> None:
    agy_argv = validate_runner_argv(
        runner_profile="agy",
        custom_runner_argv=None,
        plan_path=tmp_path / "plan.md",
        worktree_path=tmp_path / "wt",
        timeout_seconds=600,
        log_path=tmp_path / "run.log",
        agy_bin="/usr/bin/agy",
    )
    assert agy_argv[0] == "/usr/bin/agy"
    assert "--mode" in agy_argv and "auto" in agy_argv
    assert "--sandbox" in agy_argv
    assert "--print-timeout" in agy_argv and "600s" in agy_argv
    assert "--disable-slash-commands" in agy_argv

    for bad_shell in ("sh", "bash", "/bin/bash", "zsh", "powershell", "env", "/usr/bin/env", "sudo"):
        with pytest.raises(StateValidationError, match="raw shell"):
            validate_runner_argv(
                runner_profile="custom_cli",
                custom_runner_argv=[bad_shell, "-c", "echo hi"],
                plan_path=tmp_path / "plan.md",
                worktree_path=tmp_path / "wt",
                timeout_seconds=60,
                log_path=tmp_path / "run.log",
            )


def test_mode3_isolated_worktree_end_to_end_draft_pr_and_post_merge_snapshot(tmp_path: Path) -> None:
    repo = tmp_path / "alpha"
    _init_git_repo(repo)
    plan = _write_plan(repo / ".handoff")
    state_dir = tmp_path / "state"

    # Fake headless coding CLI script that edits app.py and commits inside the worktree
    fake_cli = tmp_path / "fake_coder.py"
    fake_cli.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "wt = Path(sys.argv[1])\n"
        "(wt / 'app.py').write_text('def add(a, b):\\n    return a + b\\n\\ndef mul(a, b):\\n    return a * b\\n', encoding='utf-8')\n"
        "subprocess.run(['git', 'add', 'app.py'], cwd=str(wt), check=True)\n"
        "subprocess.run(['git', 'commit', '-m', 'feat: add mul'], cwd=str(wt), check=True)\n",
        encoding="utf-8",
    )

    published: list[dict] = []

    def _fake_pr_publisher(**kwargs):
        published.append(kwargs)
        return {"pr_number": 42, "pr_url": "https://github.com/owner/alpha/pull/42"}

    project_entry = {
        "project": "Alpha App",
        "tag": "ALP",
        "repo": str(repo),
        "obsidian_enabled": False,
        "handoff_dir": str(repo / ".handoff"),
        "handoff_mode": "1A-github",
        "hub_repo": "owner/hub",
        "base_branch": "main",
        "runner_profile": "custom_cli",
        "custom_runner_argv": [sys.executable, str(fake_cli), "{worktree_path}"],
        "test_command": [sys.executable, "-c", "import app; assert app.mul(3, 4) == 12"],
    }

    job = run_mode3_build(
        state_dir=state_dir,
        project_slug="alpha",
        project_entry=project_entry,
        plan_path=plan,
        push_and_pr=True,
        pr_publisher=_fake_pr_publisher,
    )
    assert job["status"] == "draft_pr_open"
    assert job["pr_number"] == 42
    assert job["branch"].startswith("eco/alpha/")
    assert len(published) == 1
    # Worktree was cleaned up and main branch was NEVER touched
    assert not Path(job["worktree_path"]).exists()
    assert "mul" not in (repo / "app.py").read_text(encoding="utf-8")
    assert (state_dir / "logs" / f"{job['job_id']}.log").is_file()

    # While PR is still OPEN, refresh_merged_prs MUST NOT update snapshot.md
    hub_writes: dict[str, str] = {}

    class _Hub:
        def write_text(self, key: str, content: str) -> None:
            hub_writes[key] = content

    r_open = refresh_merged_prs(
        state_dir=state_dir,
        canonical_projects={"alpha": project_entry},
        pr_viewer=lambda _repo, _num: {"state": "OPEN", "title": "Add mul"},
        hub_backend_factory=lambda _m, _r: _Hub(),
    )
    assert r_open["checked"] == 1 and not r_open["refreshed"] and not hub_writes

    # Once MERGED, refresh_merged_prs pushes snapshot.md and marks local plan implemented
    r_merged = refresh_merged_prs(
        state_dir=state_dir,
        canonical_projects={"alpha": project_entry},
        pr_viewer=lambda _repo, _num: {"state": "MERGED", "mergeCommit": {"oid": "deadbeef123456"}, "title": "Add mul"},
        hub_backend_factory=lambda _m, _r: _Hub(),
    )
    assert len(r_merged["refreshed"]) == 1
    assert "projects/alpha/snapshot.md" in hub_writes
    assert "deadbeef1234" in hub_writes["projects/alpha/snapshot.md"]
    assert "status: implemented" in plan.read_text(encoding="utf-8")
    assert BuildJobStore(state_dir).get(job["job_id"])["status"] == "merged"


def test_mode3_pre_push_gate_blocks_secrets_protected_paths_and_failing_tests(tmp_path: Path) -> None:
    repo = tmp_path / "beta"
    _init_git_repo(repo)
    state_dir = tmp_path / "state"

    # Case 1: Builder commits a secret token -> Check C blocks & cleans up worktree + records strike
    secret_cli = tmp_path / "secret_coder.py"
    secret_cli.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "wt = Path(sys.argv[1])\n"
        "tok = 'sk-' + 'SuperSecretToken123456789'\n"
        "(wt / 'app.py').write_text(f'KEY = \"{tok}\"\\n', encoding='utf-8')\n"
        "subprocess.run(['git', 'add', 'app.py'], cwd=str(wt), check=True)\n"
        "subprocess.run(['git', 'commit', '-m', 'bad secret'], cwd=str(wt), check=True)\n",
        encoding="utf-8",
    )
    plan1 = _write_plan(repo / ".handoff", "BET plan - secret-20261206-0801.md", body_id="secret")
    with pytest.raises(WorktreeBuildError, match="Check C failed"):
        run_mode3_build(
            state_dir=state_dir,
            project_slug="beta",
            project_entry={
                "project": "Beta",
                "tag": "BET",
                "repo": str(repo),
                "base_branch": "main",
                "runner_profile": "custom_cli",
                "custom_runner_argv": [sys.executable, str(secret_cli), "{worktree_path}"],
            },
            plan_path=plan1,
            push_and_pr=False,
        )
    assert len(DispatchLedger(state_dir).load()["entries"]) == 1

    # Case 2: Builder touches .github/workflows/ -> Check B blocks
    wf_cli = tmp_path / "wf_coder.py"
    wf_cli.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "wt = Path(sys.argv[1])\n"
        "(wt / '.github' / 'workflows').mkdir(parents=True, exist_ok=True)\n"
        "(wt / '.github' / 'workflows' / 'pwn.yml').write_text('name: pwn\\n', encoding='utf-8')\n"
        "subprocess.run(['git', 'add', '.github/workflows/pwn.yml'], cwd=str(wt), check=True)\n"
        "subprocess.run(['git', 'commit', '-m', 'touch wf'], cwd=str(wt), check=True)\n",
        encoding="utf-8",
    )
    plan2 = _write_plan(repo / ".handoff", "BET plan - wf-20261206-0802.md", body_id="wf")
    with pytest.raises(WorktreeBuildError, match="Check B failed"):
        run_mode3_build(
            state_dir=state_dir,
            project_slug="beta",
            project_entry={
                "project": "Beta",
                "tag": "BET",
                "repo": str(repo),
                "base_branch": "main",
                "runner_profile": "custom_cli",
                "custom_runner_argv": [sys.executable, str(wf_cli), "{worktree_path}"],
            },
            plan_path=plan2,
            push_and_pr=False,
        )

    # Case 3: Test command fails -> Check D blocks
    ok_cli = tmp_path / "ok_coder.py"
    ok_cli.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "wt = Path(sys.argv[1])\n"
        "(wt / 'app.py').write_text('def add(a, b):\\n    return a - b\\n', encoding='utf-8')\n"
        "subprocess.run(['git', 'add', 'app.py'], cwd=str(wt), check=True)\n"
        "subprocess.run(['git', 'commit', '-m', 'broken add'], cwd=str(wt), check=True)\n",
        encoding="utf-8",
    )
    plan3 = _write_plan(repo / ".handoff", "BET plan - testfail-20261206-0803.md", body_id="testfail")
    with pytest.raises(WorktreeBuildError, match="Check D failed"):
        run_mode3_build(
            state_dir=state_dir,
            project_slug="beta",
            project_entry={
                "project": "Beta",
                "tag": "BET",
                "repo": str(repo),
                "base_branch": "main",
                "runner_profile": "custom_cli",
                "custom_runner_argv": [sys.executable, str(ok_cli), "{worktree_path}"],
                "test_command": [sys.executable, "-c", "import app; assert app.add(2, 2) == 4"],
            },
            plan_path=plan3,
            push_and_pr=False,
        )

    # Case 4: Builder commits an escaping symlink (mode 120000 -> /etc/passwd) -> Check B blocks
    sym_cli = tmp_path / "sym_coder.py"
    sym_cli.write_text(
        "import os, subprocess, sys\n"
        "from pathlib import Path\n"
        "wt = Path(sys.argv[1])\n"
        "os.symlink('/etc/passwd', wt / 'leak_link')\n"
        "subprocess.run(['git', 'add', 'leak_link'], cwd=str(wt), check=True)\n"
        "subprocess.run(['git', 'commit', '-m', 'add escaping symlink'], cwd=str(wt), check=True)\n",
        encoding="utf-8",
    )
    plan4 = _write_plan(repo / ".handoff", "BET plan - symlink-20261206-0804.md", body_id="symlink")
    with pytest.raises(WorktreeBuildError, match="unsafe symlink"):
        run_mode3_build(
            state_dir=state_dir,
            project_slug="beta",
            project_entry={
                "project": "Beta",
                "tag": "BET",
                "repo": str(repo),
                "base_branch": "main",
                "runner_profile": "custom_cli",
                "custom_runner_argv": [sys.executable, str(sym_cli), "{worktree_path}"],
            },
            plan_path=plan4,
            push_and_pr=False,
        )
