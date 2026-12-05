"""Tests for pure-stdlib O(1) PreToolUse / Stop worktree safety hooks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from ecosystem_plugin_mcp.hook_dispatcher import evaluate_hook


def test_hook_passthrough_outside_mode3_worktrees() -> None:
    assert evaluate_hook(
        {
            "hookEventName": "PreToolUse",
            "cwd": "/tmp/normal-repo",
            "toolCall": {"name": "write_file", "args": {"Path": ".env"}},
        }
    ) == {"decision": "allow"}
    assert evaluate_hook({"hookEventName": "Stop", "cwd": "/tmp/normal-repo"}) == {}


def test_hook_blocks_protected_writes_and_bypasses_inside_worktree() -> None:
    wt_cwd = "/tmp/state/worktrees/google-ecosystem/task-1"
    for bad_path in (
        ".env",
        ".env.production",
        "keys/server.pem",
        "id_rsa",
        ".github/workflows/ci.yml",
        "/home/user/.gemini/config/config.json",
        "../outside.txt",
        "/etc/passwd",
    ):
        res = evaluate_hook(
            {
                "hookEventName": "PreToolUse",
                "cwd": wt_cwd,
                "toolCall": {"name": "write_file", "args": {"Path": bad_path}},
            }
        )
        assert res["decision"] == "deny", bad_path

    # Normal relative or in-worktree path is allowed
    assert evaluate_hook(
        {
            "hookEventName": "PreToolUse",
            "cwd": wt_cwd,
            "toolCall": {"name": "edit_file", "args": {"TargetFile": f"{wt_cwd}/src/app.py"}},
        }
    ) == {"decision": "allow"}


def test_hook_blocks_git_push_bypasses_and_allows_eco_branch_inside_worktree() -> None:
    wt_cwd = "/tmp/state/worktrees/google-ecosystem/task-1"
    for bad_cmd in (
        "git push",
        "git push origin",
        "git push origin main",
        "git push origin 'main'",
        'git push origin "HEAD:master"',
        "git -C .. push origin main",
        "git push --force origin eco/google-ecosystem/plan-1",
        "git push -f origin eco/google-ecosystem/plan-1",
        "git push origin +eco/google-ecosystem/plan-1:eco/google-ecosystem/plan-1",
        "echo $(git push origin main)",
        "echo ok && git push origin trunk",
        'cat ".env"',
        "python3 -c \"open('.env').read()\"",
    ):
        res = evaluate_hook(
            {
                "hookEventName": "PreToolUse",
                "cwd": wt_cwd,
                "toolCall": {"name": "run_command", "args": {"CommandLine": bad_cmd}},
            }
        )
        assert res["decision"] == "deny", bad_cmd

    for ok_cmd in (
        "uv run --frozen --python 3.12 pytest -q",
        "git push origin eco/google-ecosystem/plan-1",
    ):
        res = evaluate_hook(
            {
                "hookEventName": "PreToolUse",
                "cwd": wt_cwd,
                "toolCall": {"name": "run_command", "args": {"CommandLine": ok_cmd}},
            }
        )
        assert res == {"decision": "allow"}, ok_cmd


def test_ge_hook_executable_and_hooks_json_structure() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    hooks_cfg = json.loads((repo_root / "plugin" / "google-ecosystem" / "hooks.json").read_text(encoding="utf-8"))
    raw_hooks = json.dumps(hooks_cfg)
    assert "${PLUGIN_ROOT}" not in raw_hooks
    assert "./bin/ge-hook" in raw_hooks

    hook_bin = repo_root / "plugin" / "google-ecosystem" / "bin" / "ge-hook"
    payload = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "cwd": "/tmp/worktrees/proj/run-1",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin 'main'"}},
        }
    )
    proc = subprocess.run([str(hook_bin)], input=payload, text=True, capture_output=True, check=True)
    assert json.loads(proc.stdout)["decision"] == "deny"

    # Non-worktree Stop hook exits cleanly with empty JSON object
    stop_payload = json.dumps(
        {"hookEventName": "Stop", "cwd": "/tmp/repo", "executionNum": 3, "terminationReason": "NO_TOOL_CALL"}
    )
    stop_proc = subprocess.run([str(hook_bin)], input=stop_payload, text=True, capture_output=True, check=True)
    assert json.loads(stop_proc.stdout) == {}
