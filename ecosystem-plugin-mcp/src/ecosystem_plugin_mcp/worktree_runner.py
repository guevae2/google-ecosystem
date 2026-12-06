"""Phase M3 isolated git worktree builder, 4-check pre-push gate, Draft PR, and post-merge refresh."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import signal
import subprocess
from typing import Any

from ecosystem_hub_mcp.git_backends import GitHubRepoBackend, HFDatasetBackend
from ecosystem_hub_mcp.linter import (
    FRONTMATTER_RE,
    MODEL_RE,
    SECRET_PATTERNS,
    ensure_snapshot_frontmatter,
    slugify_segment,
    validate_snapshot_content,
)

from .hook_dispatcher import FORBIDDEN_FILE_PATTERNS
from .state import (
    DispatchLedger,
    ProcessLeaseManager,
    StateConflictError,
    StateValidationError,
    append_audit_jsonl,
    atomic_write_json,
    file_sha256,
    utc_iso_now,
    validate_slug,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

MAX_LOG_BYTES = 10 * 1024 * 1024  # 10 MiB hard cap per runner log
DEFAULT_BUILD_TIMEOUT_SECONDS = 1800
FORBIDDEN_SHELL_BINARIES = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "csh",
        "tcsh",
        "fish",
        "cmd",
        "cmd.exe",
        "powershell",
        "pwsh",
        "env",
        "su",
        "sudo",
    }
)
SAFE_ECO_HEAD_RE = re.compile(r"^refs/heads/eco/[a-z0-9][a-z0-9-]{0,63}/[a-z0-9][a-z0-9._-]{0,80}$")
SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,80}$")


class WorktreeBuildError(RuntimeError):
    """Raised when Mode 3 provisioning, execution, or pre-push verification fails."""


class RepoGitLock:
    """Blocking per-repo advisory file lock preventing `.git/index.lock` contention."""

    def __init__(self, state_dir: Path, project_slug: str) -> None:
        self.lock_path = Path(state_dir) / "locks" / f"git-{validate_slug(project_slug)}.lock"
        self._fh: Any = None

    def __enter__(self) -> RepoGitLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.lock_path, "a+", encoding="utf-8")
        if os.name == "nt":
            self._fh.seek(0, os.SEEK_END)
            if self._fh.tell() == 0:
                self._fh.write("0")
                self._fh.flush()
            self._fh.seek(0)
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None


class BuildJobStore:
    """Atomic 0600 store for Mode 3 worktree build & Draft PR jobs (`build-jobs.json`)."""

    def __init__(self, state_dir: Path) -> None:
        self.path = Path(state_dir) / "build-jobs.json"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "jobs": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StateValidationError(f"Corrupt build-jobs.json: {exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), dict):
            return {"version": 1, "jobs": {}}
        return {"version": 1, "jobs": raw["jobs"]}

    def save(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.path, {"version": 1, "jobs": data.get("jobs", {})})

    def upsert(self, job: dict[str, Any]) -> dict[str, Any]:
        data = self.load()
        data["jobs"][str(job["job_id"])] = job
        self.save(data)
        return job

    def get(self, job_id: str) -> dict[str, Any] | None:
        val = self.load()["jobs"].get(str(job_id or "").strip())
        return dict(val) if isinstance(val, dict) else None

    def list_jobs(self, *, project_slug: str = "") -> list[dict[str, Any]]:
        clean = validate_slug(project_slug) if project_slug else ""
        items = [
            j
            for j in self.load()["jobs"].values()
            if isinstance(j, dict) and (not clean or j.get("project_slug") == clean)
        ]
        items.sort(key=lambda j: str(j.get("created_at") or ""), reverse=True)
        return items


def _find_agy_bin() -> str | None:
    on_path = shutil.which("agy")
    if on_path:
        return on_path
    for candidate in (
        Path.home() / ".local" / "bin" / "agy",
        Path.home() / ".gemini" / "antigravity" / "bin" / "agy",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def validate_runner_argv(
    *,
    runner_profile: str,
    custom_runner_argv: list[str] | None,
    plan_path: Path,
    worktree_path: Path,
    timeout_seconds: int,
    log_path: Path,
    agy_bin: str | None = None,
) -> list[str]:
    """Build a safe `shell=False` runner command vector for `agy` or `custom_cli`."""
    if runner_profile == "agy":
        resolved = agy_bin or _find_agy_bin()
        if not resolved:
            raise WorktreeBuildError("`agy` executable not found on PATH or ~/.local/bin.")
        single_line_prompt = (
            f"Implement the approved plan at {plan_path} inside this isolated git worktree ({worktree_path}). "
            "Follow AGENTS.md, run repository tests, commit your changes on the current eco/* branch, "
            "and never push to main/master/trunk or touch .env/secret files."
        )
        return [
            resolved,
            "-p",
            single_line_prompt,
            "--mode",
            "auto",
            "--sandbox",
            "--print-timeout",
            f"{int(timeout_seconds)}s",
            "--output-format",
            "json",
            "--log-file",
            str(log_path),
            "--disable-slash-commands",
        ]

    if runner_profile == "custom_cli":
        if not custom_runner_argv or not isinstance(custom_runner_argv, list):
            raise StateValidationError("custom_runner_argv must be a non-empty list when runner_profile='custom_cli'.")
        exe_raw = str(custom_runner_argv[0]).strip()
        base_name = os.path.basename(exe_raw).lower()
        if base_name in FORBIDDEN_SHELL_BINARIES:
            raise StateValidationError(
                f"Refusing raw shell interpreter '{base_name}' in custom_runner_argv."
            )
        resolved_exe = exe_raw if (os.path.isabs(exe_raw) and os.access(exe_raw, os.X_OK)) else shutil.which(exe_raw)
        if not resolved_exe:
            raise WorktreeBuildError(f"Custom runner executable not found: '{exe_raw}'.")
        out: list[str] = [resolved_exe]
        for arg in custom_runner_argv[1:]:
            s = str(arg).replace("{plan_path}", str(plan_path)).replace("{worktree_path}", str(worktree_path))
            out.append(s)
        return out

    raise StateValidationError(f"Unsupported runner_profile '{runner_profile}'.")


def _truncate_log_if_needed(log_path: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
    if not log_path.is_file():
        return
    size = log_path.stat().st_size
    if size <= max_bytes:
        return
    keep_tail = max_bytes // 2
    with open(log_path, "rb") as fh:
        fh.seek(max(0, size - keep_tail))
        tail = fh.read()
    header = b"[ecosystem-plugin-mcp: log rotated after exceeding 10 MiB]\n"
    log_path.write_bytes(header + tail)


def run_command_to_log(
    argv: list[str],
    *,
    cwd: Path,
    log_path: Path,
    timeout_seconds: int,
    env: dict[str, str] | None = None,
) -> tuple[int, bool]:
    """Execute a `shell=False` command streaming directly to a log file (0 PIPE deadlocks)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timed_out = False
    with open(log_path, "ab") as fh:
        fh.write(f"\n$ {' '.join(argv)}\n".encode("utf-8", errors="replace"))
        fh.flush()
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=(os.name == "posix"),
        )
        try:
            rc = proc.wait(timeout=max(1, int(timeout_seconds)))
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                if os.name == "posix":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except OSError:
                pass
            proc.wait()
            rc = 124
            fh.write(f"\n[ecosystem-plugin-mcp: process group killed after {timeout_seconds}s timeout]\n".encode("utf-8"))
    if os.name == "posix" and log_path.is_file():
        os.chmod(log_path, 0o600)
    _truncate_log_if_needed(log_path)
    return rc, timed_out


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=check,
    )


def _is_protected_diff_path(rel_path: str) -> bool:
    clean = rel_path.strip()
    if not clean:
        return False
    return any(pat.search(clean) for pat in FORBIDDEN_FILE_PATTERNS)


def verify_worktree_before_push(
    *,
    worktree_path: Path,
    base_ref: str,
    expected_branch: str,
    test_command: list[str] | None,
    log_path: Path,
    test_timeout_seconds: int = 600,
) -> dict[str, Any]:
    """Run deterministic 4-check pre-push gate (Ref, Forbidden Paths, Secrets, Test Oracle)."""
    expected_full_ref = f"refs/heads/{expected_branch}"
    if not SAFE_ECO_HEAD_RE.fullmatch(expected_full_ref):
        raise WorktreeBuildError(f"Check A failed: invalid target branch '{expected_full_ref}'.")

    # Check A — Ref Guard + >= 1 commit ahead of base
    head_ref = _git(worktree_path, "symbolic-ref", "HEAD").stdout.strip()
    if head_ref != expected_full_ref:
        raise WorktreeBuildError(
            f"Check A failed: HEAD is '{head_ref}', expected '{expected_full_ref}'."
        )
    ahead = int(_git(worktree_path, "rev-list", "--count", f"{base_ref}..HEAD").stdout.strip() or "0")
    if ahead < 1:
        raise WorktreeBuildError(
            f"Check A failed: branch '{expected_branch}' has 0 commits ahead of '{base_ref}'."
        )

    # Check B — Forbidden Path & Symlink Escape Guard
    changed_files = [
        line.strip()
        for line in _git(worktree_path, "diff", "--name-only", f"{base_ref}...HEAD").stdout.splitlines()
        if line.strip()
    ]
    blocked_files = [f for f in changed_files if _is_protected_diff_path(f)]
    if blocked_files:
        raise WorktreeBuildError(
            f"Check B failed: diff touches protected path(s): {', '.join(blocked_files)}."
        )
    raw_diff = _git(worktree_path, "diff", "--raw", f"{base_ref}...HEAD").stdout.splitlines()
    wt_resolved = worktree_path.resolve()
    for line in raw_diff:
        if not line.startswith(":") or "\t" not in line:
            continue
        meta_part, path_part = line[1:].split("\t", 1)
        meta_tokens = meta_part.split()
        if len(meta_tokens) < 5:
            continue
        new_mode = meta_tokens[1]
        if new_mode != "120000":
            continue
        rel_symlink = path_part.split("\t")[-1].strip()
        target = _git(worktree_path, "show", f"HEAD:{rel_symlink}", check=False).stdout.strip()
        target_parts = PurePosixPath(target).parts
        if (
            not target
            or target.startswith("/")
            or target.startswith("\\")
            or bool(re.match(r"^[A-Za-z]:", target))
            or ".." in target_parts
            or _is_protected_diff_path(target)
        ):
            raise WorktreeBuildError(
                f"Check B failed: diff adds/modifies unsafe symlink '{rel_symlink}' -> '{target}'."
            )
        resolved_link = (wt_resolved / rel_symlink).resolve()
        if not resolved_link.is_relative_to(wt_resolved):
            raise WorktreeBuildError(
                f"Check B failed: symlink '{rel_symlink}' resolves outside worktree."
            )

    # Check C — Diff Secret Scan (added lines)
    diff_text = _git(worktree_path, "diff", f"{base_ref}...HEAD").stdout
    added_lines = [
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    added_blob = "\n".join(added_lines)
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(added_blob):
            raise WorktreeBuildError(f"Check C failed: potential secret detected in diff ({label}).")

    # Check D — Repository Test Oracle
    test_rc = 0
    if test_command:
        exe = str(test_command[0]).strip()
        if os.path.basename(exe).lower() in FORBIDDEN_SHELL_BINARIES:
            raise WorktreeBuildError(f"Check D failed: refusing raw shell '{exe}' in test_command.")
        test_rc, timed_out = run_command_to_log(
            test_command,
            cwd=worktree_path,
            log_path=log_path,
            timeout_seconds=test_timeout_seconds,
        )
        if timed_out or test_rc != 0:
            raise WorktreeBuildError(
                f"Check D failed: test command exited {test_rc}" + (" (timed out)." if timed_out else ".")
            )

    return {
        "head_ref": head_ref,
        "commits_ahead": ahead,
        "changed_files": changed_files,
        "test_exit_code": test_rc,
    }


def _scrubbed_runner_env() -> dict[str, str]:
    """Drop obvious hub/secret env vars from autonomous runner subprocesses while keeping PATH/HOME."""
    drop_prefixes = ("HANDOFF_", "JWT_SIGNING", "OAUTH_CLIENT_SECRET")
    return {
        k: v
        for k, v in os.environ.items()
        if not any(k.startswith(pref) for pref in drop_prefixes)
    }


def _resolve_base_ref(repo_path: Path, base_branch: str) -> str:
    """Fetch origin/<base_branch> if origin exists; fall back to local branch for offline/sandbox repos."""
    remotes = _git(repo_path, "remote", check=False).stdout.splitlines()
    if "origin" in [r.strip() for r in remotes]:
        fetch_res = _git(repo_path, "fetch", "origin", base_branch, check=False)
        if fetch_res.returncode == 0:
            origin_ref = f"origin/{base_branch}"
            if _git(repo_path, "rev-parse", "--verify", origin_ref, check=False).returncode == 0:
                return origin_ref
    if _git(repo_path, "rev-parse", "--verify", base_branch, check=False).returncode == 0:
        return base_branch
    return "HEAD"


def _save_quarantine_patch(state_dir: Path, job_id: str, worktree_path: Path, base_ref: str) -> str | None:
    try:
        patch = _git(worktree_path, "diff", base_ref, check=False).stdout
        if not patch.strip():
            return None
        qdir = Path(state_dir) / "quarantine"
        qdir.mkdir(parents=True, exist_ok=True)
        qpath = qdir / f"{job_id}.patch"
        qpath.write_text(patch, encoding="utf-8")
        if os.name == "posix":
            os.chmod(qpath, 0o600)
        return str(qpath)
    except Exception:
        return None


def _default_push_and_draft_pr(
    *,
    repo_path: Path,
    worktree_path: Path,
    base_branch: str,
    branch_name: str,
    plan_title: str,
    gate_summary: dict[str, Any],
    state_dir: Path,
    job_id: str,
    project_slug: str | None = None,
) -> dict[str, Any]:
    lock_slug = project_slug or branch_name.split("/")[1]
    with RepoGitLock(state_dir, lock_slug):
        push_res = _git(
            worktree_path,
            "push",
            "origin",
            f"refs/heads/{branch_name}:refs/heads/{branch_name}",
            check=False,
        )
        if push_res.returncode != 0:
            raise WorktreeBuildError(f"git push failed: {(push_res.stderr or push_res.stdout).strip()}")

    body_path = Path(state_dir) / "logs" / f"{job_id}-pr-body.md"
    body_path.parent.mkdir(parents=True, exist_ok=True)
    body_path.write_text(
        f"## Automated Mode 3 Draft PR\n\n"
        f"- **Plan:** {plan_title}\n"
        f"- **Branch:** `{branch_name}`\n"
        f"- **Commits:** {gate_summary['commits_ahead']}\n"
        f"- **Files changed:** {len(gate_summary['changed_files'])}\n"
        f"- **Verification gate:** 4/4 checks passed (Ref Guard, Forbidden Paths, Secret Scan, Test Oracle)\n",
        encoding="utf-8",
    )
    gh_bin = shutil.which("gh") or "/usr/bin/gh"
    try:
        pr_proc = subprocess.run(
            [
                gh_bin,
                "pr",
                "create",
                "--draft",
                "--base",
                base_branch,
                "--head",
                branch_name,
                "--title",
                f"[Draft] {plan_title[:72]}",
                "--body-file",
                str(body_path),
            ],
            cwd=str(repo_path),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    finally:
        body_path.unlink(missing_ok=True)
    if pr_proc.returncode != 0:
        raise WorktreeBuildError(f"gh pr create --draft failed: {(pr_proc.stderr or pr_proc.stdout).strip()}")
    pr_url = pr_proc.stdout.strip().splitlines()[-1].strip() if pr_proc.stdout.strip() else ""
    pr_num_match = re.search(r"/pull/(\d+)", pr_url)
    return {
        "pr_url": pr_url,
        "pr_number": int(pr_num_match.group(1)) if pr_num_match else None,
    }


def run_mode3_build(
    *,
    state_dir: Path,
    project_slug: str,
    project_entry: dict[str, Any],
    plan_path: str | Path,
    runner_profile: str | None = None,
    custom_runner_argv: list[str] | None = None,
    test_command: list[str] | None = None,
    build_timeout_seconds: int | None = None,
    push_and_pr: bool = True,
    pr_publisher: Any = None,
    agy_bin: str | None = None,
) -> dict[str, Any]:
    """Execute one isolated Mode 3 worktree build -> 4-check gate -> Draft PR (never touches main)."""
    slug = validate_slug(project_slug)
    repo_raw = str(project_entry.get("repo") or "").strip()
    if not repo_raw or not Path(repo_raw).expanduser().is_dir():
        raise StateValidationError(f"Repository directory missing for '{slug}': '{repo_raw}'.")
    repo_path = Path(repo_raw).expanduser().resolve()

    resolved_plan = Path(plan_path).expanduser().resolve()
    if not resolved_plan.is_file() or resolved_plan.is_symlink():
        raise StateValidationError(f"Approved plan file missing or symlink: '{plan_path}'.")
    plan_sha = file_sha256(resolved_plan)

    ledger = DispatchLedger(state_dir)
    blocked, block_reason = ledger.is_blocked(slug, plan_sha)
    if blocked:
        raise StateConflictError(f"Plan '{resolved_plan.name}' is blocked in dispatch ledger ({block_reason}).")

    base_branch = str(project_entry.get("base_branch") or "main").strip()
    if not SAFE_BRANCH_RE.fullmatch(base_branch) or ".." in base_branch:
        raise StateValidationError(f"Invalid base_branch '{base_branch}'.")

    effective_profile = str(runner_profile or project_entry.get("runner_profile") or "agy")
    effective_custom_argv = custom_runner_argv if custom_runner_argv is not None else project_entry.get("custom_runner_argv")
    effective_test_cmd = test_command if test_command is not None else project_entry.get("test_command")
    effective_timeout = int(build_timeout_seconds or project_entry.get("build_timeout_seconds") or DEFAULT_BUILD_TIMEOUT_SECONDS)

    job_id = f"bld-{slug[:18]}-{secrets.token_hex(4)}"
    plan_stem = slugify_segment(resolved_plan.stem[:40], field_name="plan")
    branch_name = f"eco/{slug}/{plan_stem}-{job_id[-4:]}"
    worktree_path = (Path(state_dir) / "worktrees" / slug / job_id).resolve()
    log_path = (Path(state_dir) / "logs" / f"{job_id}.log").resolve()

    lease_mgr = ProcessLeaseManager(state_dir)
    lease_mgr.acquire(slug, job_id)
    store = BuildJobStore(state_dir)

    job: dict[str, Any] = {
        "job_id": job_id,
        "execution_id": f"exec-{secrets.token_hex(6)}",
        "project_slug": slug,
        "repo": str(repo_path),
        "plan_path": str(resolved_plan),
        "plan_sha256": plan_sha,
        "base_branch": base_branch,
        "branch": branch_name,
        "worktree_path": str(worktree_path),
        "runner_profile": effective_profile,
        "status": "running",
        "log_job_id": job_id,
        "pr_number": None,
        "pr_url": None,
        "merge_commit": None,
        "quarantine_patch": None,
        "created_at": utc_iso_now(),
        "updated_at": utc_iso_now(),
        "error": None,
    }
    store.upsert(job)

    base_ref = base_branch
    worktree_created = False
    try:
        with RepoGitLock(state_dir, slug):
            base_ref = _resolve_base_ref(repo_path, base_branch)
            _git(repo_path, "config", "--get", "extensions.worktreeConfig", check=False)
            worktree_path.parent.mkdir(parents=True, exist_ok=True)
            add_res = _git(
                repo_path,
                "worktree",
                "add",
                "-b",
                branch_name,
                "--",
                str(worktree_path),
                base_ref,
                check=False,
            )
            if add_res.returncode != 0:
                raise WorktreeBuildError(
                    f"git worktree add failed: {(add_res.stderr or add_res.stdout).strip()}"
                )
            worktree_created = True

        argv = validate_runner_argv(
            runner_profile=effective_profile,
            custom_runner_argv=effective_custom_argv,
            plan_path=resolved_plan,
            worktree_path=worktree_path,
            timeout_seconds=effective_timeout,
            log_path=log_path,
            agy_bin=agy_bin,
        )
        rc, timed_out = run_command_to_log(
            argv,
            cwd=worktree_path,
            log_path=log_path,
            timeout_seconds=effective_timeout,
            env=_scrubbed_runner_env(),
        )
        if timed_out:
            job["status"] = "timed_out"
            raise WorktreeBuildError(f"Builder timed out after {effective_timeout}s.")
        if rc != 0:
            raise WorktreeBuildError(f"Builder exited with code {rc} (see log {job_id}).")

        gate = verify_worktree_before_push(
            worktree_path=worktree_path,
            base_ref=base_ref,
            expected_branch=branch_name,
            test_command=effective_test_cmd,
            log_path=log_path,
            test_timeout_seconds=min(effective_timeout, 600),
        )
        job["gate"] = gate

        if push_and_pr:
            publish = pr_publisher or _default_push_and_draft_pr
            pr_info = publish(
                repo_path=repo_path,
                worktree_path=worktree_path,
                base_branch=base_branch,
                branch_name=branch_name,
                plan_title=resolved_plan.stem,
                gate_summary=gate,
                state_dir=state_dir,
                job_id=job_id,
                project_slug=slug,
            )
            job["pr_url"] = pr_info.get("pr_url")
            job["pr_number"] = pr_info.get("pr_number")
            job["status"] = "draft_pr_open"
        else:
            job["status"] = "verified_local"

        ledger.record_success(slug, plan_sha)
        job["updated_at"] = utc_iso_now()
        store.upsert(job)
        append_audit_jsonl(
            state_dir,
            {
                "action": "mode3:completed",
                "job_id": job_id,
                "project_slug": slug,
                "status": job["status"],
                "branch": branch_name,
                "pr_url": job["pr_url"],
            },
        )
        return job
    except Exception as exc:
        if worktree_created:
            job["quarantine_patch"] = _save_quarantine_patch(state_dir, job_id, worktree_path, base_ref)
        if job["status"] != "timed_out":
            job["status"] = "failed"
        job["error"] = str(exc)[:500]
        job["updated_at"] = utc_iso_now()
        store.upsert(job)
        ledger.record_failure(slug, plan_sha, str(exc))
        append_audit_jsonl(
            state_dir,
            {
                "action": "mode3:failed",
                "job_id": job_id,
                "project_slug": slug,
                "error": job["error"],
                "quarantine_patch": job["quarantine_patch"],
            },
        )
        raise
    finally:
        if worktree_created:
            with RepoGitLock(state_dir, slug):
                _git(repo_path, "worktree", "remove", "--force", "--", str(worktree_path), check=False)
                _git(repo_path, "worktree", "prune", check=False)
        lease_mgr.release(slug, job_id)


def _mark_local_plan_implemented(plan_path_str: str) -> bool:
    p = Path(plan_path_str)
    if not p.is_file() or p.is_symlink():
        return False
    text = p.read_text(encoding="utf-8", errors="replace")
    m = FRONTMATTER_RE.match(text)
    if not m:
        return False
    fm_body = m.group(1)
    updated_fm = re.sub(r"(?m)^status\s*:\s*[A-Za-z0-9_-]+\s*$", "status: implemented", fm_body)
    if updated_fm == fm_body and not re.search(r"(?m)^status\s*:", fm_body):
        updated_fm = fm_body + "\nstatus: implemented"
    new_text = f"---\n{updated_fm}\n---\n{text[m.end():]}"
    p.write_text(new_text, encoding="utf-8")
    return True


def _default_query_pr_state(repo_path: Path, pr_number: int) -> dict[str, Any]:
    gh_bin = shutil.which("gh") or "/usr/bin/gh"
    proc = subprocess.run(
        [gh_bin, "pr", "view", str(pr_number), "--json", "state,mergeCommit,title"],
        cwd=str(repo_path),
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        return {"state": "UNKNOWN", "error": (proc.stderr or proc.stdout).strip()}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"state": "UNKNOWN"}


def refresh_merged_prs(
    *,
    state_dir: Path,
    canonical_projects: dict[str, dict[str, Any]],
    pr_viewer: Any = None,
    snapshot_drafter: Any = None,
    hub_backend_factory: Any = None,
) -> dict[str, Any]:
    """Check open Mode 3 Draft PRs and push updated `snapshot.md` ONLY once `state == 'MERGED'`."""
    store = BuildJobStore(state_dir)
    viewer = pr_viewer or _default_query_pr_state
    checked = 0
    refreshed: list[dict[str, Any]] = []
    skipped_open: list[str] = []

    for job in store.list_jobs():
        if job.get("status") != "draft_pr_open" or not job.get("pr_number"):
            continue
        checked += 1
        slug = str(job["project_slug"])
        repo_path = Path(str(job["repo"]))
        info = viewer(repo_path, int(job["pr_number"]))
        pr_state = str(info.get("state") or "").upper()
        if pr_state != "MERGED":
            skipped_open.append(str(job["job_id"]))
            continue

        merge_obj = info.get("mergeCommit") or {}
        merge_sha = (
            str(merge_obj.get("oid") or "")[:12]
            if isinstance(merge_obj, dict)
            else str(merge_obj or "")[:12]
        ) or "merged"
        pr_title = MODEL_RE.sub("the builder", str(info.get("title") or job.get("branch") or "Merged change"))
        entry = canonical_projects.get(slug, {})
        project_name = MODEL_RE.sub("Project", str(entry.get("project") or slug))

        if snapshot_drafter is not None:
            raw_snapshot = snapshot_drafter(
                project_name=project_name,
                merge_sha=merge_sha,
                pr_title=pr_title,
                changed_files=(job.get("gate") or {}).get("changed_files", []),
            )
        else:
            files_list = (job.get("gate") or {}).get("changed_files", [])
            raw_snapshot = (
                f"# Project Snapshot: {project_name}\n\n"
                f"- **Latest Merged Commit:** `{merge_sha}`\n"
                f"- **PR:** #{job['pr_number']} ({pr_title})\n"
                f"- **Branch:** `{job.get('branch')}`\n"
                f"- **Files Updated:** {len(files_list)}\n"
                f"- **Execution ID:** `{job.get('execution_id')}`\n"
            )

        snapshot_md = ensure_snapshot_frontmatter(
            raw_snapshot,
            project=project_name,
            project_slug=slug,
            tag=str(entry.get("tag") or "PR"),
            git_sha=merge_sha,
        )
        validate_snapshot_content(snapshot_md)

        pushed_target: str | None = None
        mode = str(entry.get("handoff_mode") or "")
        hub_repo = str(entry.get("hub_repo") or "")
        rel_key = f"projects/{slug}/snapshot.md"
        if hub_backend_factory is not None:
            backend = hub_backend_factory(mode, hub_repo)
            backend.write_text(rel_key, snapshot_md)
            pushed_target = f"{hub_repo}/{rel_key}" if hub_repo else rel_key
        elif mode == "1A-github" and hub_repo:
            GitHubRepoBackend(hub_repo).write_text(rel_key, snapshot_md)
            pushed_target = f"{hub_repo}/{rel_key}"
        elif mode == "1A-hf" and hub_repo:
            HFDatasetBackend(hub_repo).write_text(rel_key, snapshot_md)
            pushed_target = f"{hub_repo}/{rel_key}"

        marked_impl = _mark_local_plan_implemented(str(job.get("plan_path") or ""))
        job["status"] = "merged"
        job["merge_commit"] = merge_sha
        job["snapshot_pushed"] = pushed_target
        job["plan_marked_implemented"] = marked_impl
        job["updated_at"] = utc_iso_now()
        store.upsert(job)
        refreshed.append(
            {
                "job_id": job["job_id"],
                "project_slug": slug,
                "pr_number": job["pr_number"],
                "merge_commit": merge_sha,
                "snapshot_pushed": pushed_target,
                "plan_marked_implemented": marked_impl,
            }
        )
        append_audit_jsonl(
            state_dir,
            {
                "action": "mode3:merged_snapshot_refresh",
                "job_id": job["job_id"],
                "project_slug": slug,
                "merge_commit": merge_sha,
                "snapshot_pushed": pushed_target,
            },
        )

    return {
        "checked": checked,
        "refreshed": refreshed,
        "still_open": skipped_open,
    }
