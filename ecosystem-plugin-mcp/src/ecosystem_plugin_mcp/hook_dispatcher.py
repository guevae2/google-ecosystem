"""Pure-stdlib O(1) Antigravity hook evaluator for PreToolUse and Stop safety gates."""

from __future__ import annotations

import os
import re
import shlex
from typing import Any

# Detect whether the agent cwd sits inside an isolated Mode 3 worktree.
WORKTREE_CWD_RE = re.compile(r"(?:^|[\\/])(?:\.worktrees|worktrees)(?:[\\/]|$)")

# Protected targets that Mode 3 autonomous worktrees must never write or exfiltrate.
FORBIDDEN_FILE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\\/])\.env(?:\.|$)", re.I),
    re.compile(r"\.(?:pem|key|p12|pfx)$", re.I),
    re.compile(r"(?:^|[\\/])(?:id_rsa|id_ed25519|id_ecdsa)(?:\.|$)", re.I),
    re.compile(r"(?:^|[\\/])\.github[\\/]workflows(?:[\\/]|$)", re.I),
    re.compile(r"(?:^|[\\/])\.gemini(?:[\\/]|$)", re.I),
    re.compile(r"(?:^|[\\/])\.git(?:[\\/]|$)", re.I),
)

SHELL_PROTECTED_PATH_RE = re.compile(
    r"(?:^|[\s'\"=/(,])(?:\.env(?:\.[A-Za-z0-9_.-]+)?|\.github/workflows/|~/.gemini/|\.gemini/|id_rsa\b|id_ed25519\b|[^/\s'\"]+\.(?:pem|key)\b)",
    re.I,
)
SAFE_ECO_REFSPEC_RE = re.compile(r"^(?:refs/heads/)?eco/[A-Za-z0-9._/-]+$")
GIT_WITH_ARG_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
MAX_STOP_CONTINUATIONS = 3


def is_mode3_worktree_cwd(cwd: str | None) -> bool:
    """Return True only when cwd resides inside a Mode 3 isolated worktree directory."""
    if not cwd:
        return False
    norm = os.path.normpath(str(cwd))
    return bool(WORKTREE_CWD_RE.search(norm))


def _is_forbidden_path(raw_path: str, *, cwd: str = "") -> str | None:
    clean = str(raw_path or "").strip()
    if not clean:
        return None
    for pat in FORBIDDEN_FILE_PATTERNS:
        if pat.search(clean):
            return f"Blocked access to protected path '{clean}' inside Mode 3 worktree."
    # Block writes escaping the isolated worktree via .. traversal or absolute paths outside cwd.
    norm_clean = os.path.normpath(clean)
    if norm_clean == ".." or norm_clean.startswith(f"..{os.sep}") or "/../" in f"/{clean}/":
        return f"Blocked parent traversal path '{clean}' inside Mode 3 worktree."
    if cwd and os.path.isabs(clean):
        norm_cwd = os.path.realpath(cwd)
        norm_target = os.path.realpath(clean)
        if not (norm_target == norm_cwd or norm_target.startswith(norm_cwd + os.sep)):
            return f"Blocked write outside isolated worktree cwd: '{clean}'."
    return None


def _split_shell_segments(cmd: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"(?:&&|\|\||;|\||\n|\$\(|\)|`)", cmd) if seg.strip()]


def _inspect_git_push_segment(tokens: list[str]) -> str | None:
    """Inspect a single tokenized shell segment starting with `git ... push ...`."""
    idx = 0
    if not tokens:
        return None
    if os.path.basename(tokens[0]) != "git":
        return None
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "push":
            idx += 1
            break
        if tok in GIT_WITH_ARG_FLAGS:
            idx += 2
            continue
        if tok.startswith(("-C", "-c", "--git-dir=", "--work-tree=")):
            idx += 1
            continue
        idx += 1
    else:
        return None  # Not a `git push` subcommand

    rest = tokens[idx:]
    positionals: list[str] = []
    skip_next = False
    for tok in rest:
        if skip_next:
            skip_next = False
            continue
        if tok in {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}:
            skip_next = True
            continue
        if tok in {"--force", "--force-with-lease", "--force-if-includes", "-f", "--all", "--mirror", "--delete", "-d"}:
            return f"Blocked unsafe git push flag '{tok}' inside Mode 3 worktree."
        if tok.startswith("--force="):
            return "Blocked force git push inside Mode 3 worktree."
        if tok.startswith("-"):
            continue
        positionals.append(tok)

    # Require explicit remote + explicit `eco/...` refspec (forbid bare `git push` and trunk pushes).
    if len(positionals) < 2:
        return "Blocked implicit git push inside Mode 3 worktree; require explicit `eco/...` branch push."
    for ref in positionals[1:]:
        clean_ref = ref.strip("'\"")
        if clean_ref.startswith("+"):
            return f"Blocked force refspec '{clean_ref}' inside Mode 3 worktree."
        dst = clean_ref.split(":", 1)[-1].lower()
        if dst in {"main", "master", "trunk", "refs/heads/main", "refs/heads/master", "refs/heads/trunk"}:
            return f"Blocked git push to trunk ref '{clean_ref}' inside Mode 3 worktree."
        if not SAFE_ECO_REFSPEC_RE.fullmatch(dst):
            return f"Blocked git push outside `eco/*` branch namespace ('{clean_ref}')."
    return None


def _evaluate_command_line(cmd: str) -> str | None:
    if SHELL_PROTECTED_PATH_RE.search(cmd):
        return "Blocked shell access to protected secret/config paths inside Mode 3 worktree."
    for seg in _split_shell_segments(cmd):
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        # Handle env/sudo/timeout/subshell prefixes cleanly by scanning from any `git` token.
        stripped = [t.strip("()`") for t in tokens if t.strip("()`")]
        for pos, tok in enumerate(stripped):
            if os.path.basename(tok) == "git":
                err = _inspect_git_push_segment(stripped[pos:])
                if err:
                    return err
                break
    return None


def _evaluate_pre_tool_use(payload: dict[str, Any], *, cwd: str) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}
    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    if tool_name in {"write_file", "edit_file"}:
        for key in ("Path", "TargetFile", "path", "target_file"):
            val = args.get(key)
            if isinstance(val, str):
                reason = _is_forbidden_path(val, cwd=cwd)
                if reason:
                    return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}

    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        if not cmd:
            return {"decision": "allow"}
        reason = _evaluate_command_line(cmd)
        if reason:
            return {"decision": "deny", "reason": reason}
    return {"decision": "allow"}


def _evaluate_stop(payload: dict[str, Any]) -> dict[str, Any]:
    """Allow normal completion; zero disk writes and strict continuation cap."""
    if payload.get("continuationActive"):
        return {}
    if str(payload.get("terminationReason") or "") != "NO_TOOL_CALL":
        return {}
    try:
        exec_num = int(payload.get("executionNum") or 0)
    except (TypeError, ValueError):
        exec_num = 0
    if exec_num >= MAX_STOP_CONTINUATIONS:
        return {}
    return {}


def evaluate_hook(payload: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a single Antigravity hook stdin JSON payload in O(1) memory and time."""
    if not isinstance(payload, dict):
        return {"decision": "allow"}
    event = str(payload.get("hookEventName") or "")
    cwd = str(payload.get("cwd") or "")
    if not cwd and isinstance(payload.get("workspacePaths"), list) and payload["workspacePaths"]:
        cwd = str(payload["workspacePaths"][0] or "")

    # Fast path outside Mode 3 isolated worktrees: zero interference with normal interactive sessions.
    if not is_mode3_worktree_cwd(cwd):
        if event == "PreToolUse":
            return {"decision": "allow"}
        return {}

    if event == "PreToolUse":
        return _evaluate_pre_tool_use(payload, cwd=cwd)
    if event == "Stop":
        return _evaluate_stop(payload)
    return {}
