"""Sync _Handoff notes, auto-tag _Inbox plans, push snapshots, and log Colab Run Cards."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from .linter import (
    FRONTMATTER_RE,
    LintError,
    MAX_RUN_CARD_BYTES,
    ensure_snapshot_frontmatter,
    parse_frontmatter_fields,
    slugify_segment,
    validate_content,
    validate_filename,
    validate_inbox_filename,
    validate_run_card,
    validate_snapshot_content,
    validate_tag,
)
from .git_backends import GitHubRepoBackend, HFDatasetBackend
from .storage import GCSBackend, LocalFilesystemBackend, StorageBackend


def _default_dest_dir() -> str:
    env_dir = os.environ.get("HANDOFF_DIR", "").strip()
    if env_dir:
        return env_dir
    return os.path.join(os.path.expanduser("~"), "Documents", "Obsidian Vault", "_Handoff")


def _default_registry_path(explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return os.path.realpath(os.path.expanduser(explicit.strip()))
    env_reg = os.environ.get("ECOSYSTEM_REGISTRY_PATH", "").strip()
    if env_reg:
        return os.path.realpath(os.path.expanduser(env_reg))
    return os.path.realpath(
        os.path.join(os.path.expanduser("~"), ".config", "google-ecosystem", "projects.json")
    )


DEFAULT_DEST_DIR = _default_dest_dir()
DEFAULT_DOC_CHECK_SCRIPT = os.environ.get("VAULT_DOC_CHECK_SCRIPT", "").strip()


def load_project_registry(registry_path: str | None = None) -> dict[str, dict[str, Any]]:
    """Load local `projects.json` mapping `<project-slug> -> project metadata`."""
    path = _default_registry_path(registry_path)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise LintError(f"Failed to read project registry {path}: {exc}") from exc
    projects = data.get("projects", {}) if isinstance(data, dict) else {}
    return projects if isinstance(projects, dict) else {}


def _extract_frontmatter_status(content: str) -> str | None:
    match = FRONTMATTER_RE.match(content)
    if not match:
        return None
    for line in re.split(r"\r?\n", match.group(1)):
        m = re.match(r"^status\s*:\s*([A-Za-z0-9_-]+)\s*$", line)
        if m:
            return m.group(1).strip().lower()
    return None


def _resolve_registry_entry(
    registry: dict[str, dict[str, Any]],
    proj_slug: str,
    project_display: str,
) -> dict[str, Any] | None:
    entry = registry.get(proj_slug)
    if entry is None and project_display:
        target_cf = project_display.strip().casefold()
        for candidate in registry.values():
            if str(candidate.get("project", "")).strip().casefold() == target_cf:
                entry = candidate
                break
    if not isinstance(entry, dict):
        return None
    try:
        tag = validate_tag(str(entry.get("tag", "")))
    except LintError:
        return None
    folder = str(entry.get("folder", "")).strip()
    vault = str(entry.get("vault", "")).strip()
    if not tag or not folder or not vault:
        return None
    if not (os.path.isdir(folder) and os.path.isdir(vault)):
        return None
    return {**entry, "tag": tag}


def sync_gcs_to_local(
    gcs_backend: StorageBackend,
    local_backend: LocalFilesystemBackend,
    *,
    tag: str | None = None,
    status_filter: str = "approved",
    dry_run: bool = False,
    include_inbox: bool = False,
    registry_path: str | None = None,
) -> dict[str, list]:
    """Pull notes from remote GCS backend, optionally auto-tagging `_Inbox/` via registry."""
    normalized_filter = status_filter.strip().lower()
    if normalized_filter not in {"approved", "draft", "implemented", "all"}:
        raise ValueError(f"Unsupported status filter '{status_filter}'.")

    tag_filter = validate_tag(tag)
    touched_handoff_dirs: list[str] = [local_backend.root_dir]
    result: dict[str, list] = {
        "synced": [],
        "unchanged": [],
        "skipped_status": [],
        "rejected": [],
        "archived_previous": [],
    }

    for filename in gcs_backend.list_notes(tag=tag_filter):
        try:
            valid_name = validate_filename(filename)
            content = gcs_backend.read_note(valid_name)
            validate_content(content)
        except LintError as exc:
            result["rejected"].append({"filename": filename, "reason": str(exc)})
            continue

        note_status = _extract_frontmatter_status(content)
        if normalized_filter != "all" and note_status != normalized_filter:
            result["skipped_status"].append(
                {"filename": valid_name, "status": note_status or "missing"}
            )
            continue

        try:
            existing = local_backend.read_note(valid_name)
        except FileNotFoundError:
            existing = None

        if existing == content:
            result["unchanged"].append(valid_name)
            continue

        if not dry_run:
            if existing is not None:
                archived_to = local_backend.archive_note(valid_name)
                result["archived_previous"].append(archived_to)
            local_backend.save_note(valid_name, content)
        result["synced"].append(valid_name)

    if not include_inbox:
        return result

    result["inbox_auto_tagged"] = []
    result["inbox_archived"] = []
    result["unmatched_projects"] = []

    registry = load_project_registry(registry_path)
    for inbox_name in gcs_backend.list_inbox_plans():
        try:
            proj_slug, title_slug = validate_inbox_filename(inbox_name)
            content = gcs_backend.read_inbox_plan(inbox_name)
            validate_content(content)
        except LintError as exc:
            result["rejected"].append({"filename": f"_Inbox/{inbox_name}", "reason": str(exc)})
            continue

        note_status = _extract_frontmatter_status(content)
        if normalized_filter != "all" and note_status != normalized_filter:
            result["skipped_status"].append(
                {"filename": f"_Inbox/{inbox_name}", "status": note_status or "missing"}
            )
            continue

        fm_fields = parse_frontmatter_fields(content)
        project_display = fm_fields.get("project", proj_slug)
        matched = _resolve_registry_entry(registry, proj_slug, project_display)
        if matched is None:
            result["unmatched_projects"].append(
                {
                    "filename": f"_Inbox/{inbox_name}",
                    "project_slug": proj_slug,
                    "project": project_display,
                    "hint": "Run ecosystem-init --from-inbox <plan_file> --tag <TAG> --vault <VAULT>",
                }
            )
            continue

        matched_tag = matched["tag"]
        if tag_filter and matched_tag != tag_filter:
            continue

        target_name = validate_filename(f"{matched_tag} plan - {title_slug}.md")
        matched_handoff_dir = os.path.realpath(os.path.join(matched["vault"], "_Handoff"))
        if not dry_run and matched_handoff_dir not in touched_handoff_dirs:
            touched_handoff_dirs.append(matched_handoff_dir)
        if matched_handoff_dir == local_backend.root_dir:
            target_backend: LocalFilesystemBackend | None = local_backend
        elif dry_run:
            target_backend = None
        else:
            target_backend = LocalFilesystemBackend(matched_handoff_dir)

        if target_backend is not None:
            try:
                existing_local = target_backend.read_note(target_name)
            except FileNotFoundError:
                existing_local = None
        else:
            candidate_path = os.path.realpath(os.path.join(matched_handoff_dir, target_name))
            if os.path.dirname(candidate_path) == matched_handoff_dir and os.path.isfile(candidate_path):
                with open(candidate_path, encoding="utf-8") as fh:
                    existing_local = fh.read()
            else:
                existing_local = None

        if not dry_run:
            assert target_backend is not None
            if existing_local is not None and existing_local != content:
                archived_local = target_backend.archive_note(target_name)
                result["archived_previous"].append(archived_local)
            if existing_local != content:
                target_backend.save_note(target_name, content)
            archived_remote = gcs_backend.archive_inbox_plan(inbox_name)
            result["inbox_archived"].append(archived_remote)

        result["inbox_auto_tagged"].append(
            {"from": f"_Inbox/{inbox_name}", "to": target_name, "tag": matched_tag}
        )

    result["touched_handoff_dirs"] = touched_handoff_dirs
    return result


def push_snapshot(
    remote_backend: StorageBackend,
    *,
    project: str,
    tag: str,
    content: str,
    git_sha: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate, normalize, and publish a <=16 KiB 1-page Project Snapshot to `_Snapshots/`."""
    valid_tag = validate_tag(tag)
    if not valid_tag:
        raise LintError("push-snapshot requires a non-empty 2-5 uppercase letter tag.")
    project_slug = slugify_segment(project, "project")
    validate_snapshot_content(content)
    rendered = ensure_snapshot_frontmatter(
        content,
        project=project,
        project_slug=project_slug,
        tag=valid_tag,
        git_sha=git_sha,
    )
    validate_snapshot_content(rendered)
    byte_len = len(rendered.encode("utf-8"))

    is_project_tree = remote_backend.backend_name in {"github", "hf"}
    if dry_run:
        return {
            "pushed": f"projects/{project_slug}/snapshot.md" if is_project_tree else f"_Snapshots/{project_slug}.md",
            "archived_previous": None,
            "bytes": byte_len,
            "dry_run": True,
        }

    saved = remote_backend.save_snapshot(project_slug, rendered)
    saved_ref = saved["saved"] or f"{project_slug}.md"
    return {
        "pushed": saved_ref if is_project_tree else f"_Snapshots/{saved_ref}",
        "archived_previous": saved["archived_previous"],
        "bytes": byte_len,
        "dry_run": False,
    }


def log_run_card(
    remote_backend: StorageBackend,
    payload: dict[str, Any],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate a Colab Run Card and upload it as an immutable JSON under `_Runs/`."""
    normalized = validate_run_card(payload)
    ts_utc = datetime.fromisoformat(normalized["created_at"].replace("Z", "+00:00")).astimezone(
        timezone.utc
    )
    filename = f"{ts_utc.strftime('%Y%m%dT%H%M%SZ')}-{normalized['run_id']}.json"

    json_text = json.dumps(normalized, indent=2, ensure_ascii=False) + "\n"
    if len(json_text.encode("utf-8")) > MAX_RUN_CARD_BYTES:
        json_text = json.dumps(normalized, separators=(",", ":"), ensure_ascii=False) + "\n"

    is_project_tree = remote_backend.backend_name in {"github", "hf"}
    if dry_run:
        return {
            "logged": (
                f"projects/{normalized['project_slug']}/runs/{filename}"
                if is_project_tree
                else f"_Runs/{normalized['project_slug']}/{filename}"
            ),
            "dry_run": True,
            "card": normalized,
        }

    saved_rel = remote_backend.save_run_card(normalized["project_slug"], filename, json_text)
    return {
        "logged": saved_rel if is_project_tree else f"_Runs/{saved_rel}",
        "dry_run": False,
        "card": normalized,
    }


def _find_ecosystem_check_bin() -> str | None:
    """Locate ecosystem-check on PATH or inside the sibling ecosystem-init venv."""
    on_path = shutil.which("ecosystem-check")
    if on_path:
        return on_path
    repo_root = Path(__file__).resolve().parents[3]
    candidates = (
        repo_root / "ecosystem-init" / ".venv" / "bin" / "ecosystem-check",
        repo_root / "ecosystem-init" / ".venv" / "Scripts" / "ecosystem-check.exe",
        repo_root / "ecosystem-init" / ".venv" / "Scripts" / "ecosystem-check",
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def run_vault_doc_check(dest_dir: str, script_path: str = DEFAULT_DOC_CHECK_SCRIPT) -> tuple[int, str]:
    """Run VAULT_DOC_CHECK_SCRIPT or portable ecosystem-check against dest_dir (fail-closed)."""
    real_dest = os.path.realpath(dest_dir)
    if script_path and os.path.isfile(script_path):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                script_path,
                "--folder",
                real_dest,
                "--log",
                "none",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 or "NEEDS A LOOK" in output:
            return 1, output or "vault_doc_check script failed."
        return 0, output

    ecosystem_check_bin = _find_ecosystem_check_bin()
    if ecosystem_check_bin:
        vault_root = os.path.dirname(real_dest)
        proc = subprocess.run(
            [ecosystem_check_bin, "--vault", vault_root, "--folder", real_dest],
            capture_output=True,
            text=True,
            check=False,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 or "NEEDS A LOOK" in output:
            return 1, output or "ecosystem-check failed."
        return 0, output

    return (
        1,
        "Doc check failed: neither VAULT_DOC_CHECK_SCRIPT nor ecosystem-check was found "
        "(run scripts/install.py or install ecosystem-init).",
    )


def _build_remote_backend(
    parser: argparse.ArgumentParser,
    bucket: str | None = None,
    local_hub: str | None = None,
    github_repo: str | None = None,
    hf_repo: str | None = None,
    branch: str = "main",
    prefix: str = "_Handoff",
) -> StorageBackend:
    sources = [
        ("bucket", bucket),
        ("local_hub", local_hub),
        ("github_repo", github_repo),
        ("hf_repo", hf_repo),
    ]
    active = [(k, v) for k, v in sources if v]
    if len(active) != 1:
        parser.error("Provide exactly one remote hub source: --github-repo, --hf-repo, --bucket, or --local-hub.")
    key, value = active[0]
    try:
        if key == "github_repo":
            return GitHubRepoBackend(value, branch=branch)
        if key == "hf_repo":
            return HFDatasetBackend(value, branch=branch)
        if key == "bucket":
            return GCSBackend(bucket_name=value, prefix=prefix)
        return LocalFilesystemBackend(value)
    except LintError as exc:
        parser.error(str(exc))
    raise AssertionError("unreachable")


def _add_remote_flags(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--github-repo", default=None, help="Private GitHub hub repo (<owner>/<repo>) for 1A-github.")
    subparser.add_argument("--hf-repo", default=None, help="Private Hugging Face Dataset hub repo (<owner>/<repo>) for 1A-hf.")
    subparser.add_argument("--branch", default="main", help="Git branch for --github-repo or --hf-repo (default: main).")
    subparser.add_argument("--bucket", default=None, help="Optional GCS bucket name for 1A-cloudrun.")
    subparser.add_argument("--local-hub", default=None, help="Local hub root directory (testing/local mode).")


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `handoff-sync` (`pull`, `push-snapshot`, `log-run`)."""
    parser = argparse.ArgumentParser(prog="handoff-sync")
    subparsers = parser.add_subparsers(dest="command", required=True)

    pull = subparsers.add_parser(
        "pull",
        help="Pull and lint notes from GitHub, Hugging Face, GCS, or local hub to Obsidian.",
    )
    _add_remote_flags(pull)
    pull.add_argument("--prefix", default="_Handoff", help="Remote GCS prefix (default: _Handoff).")
    pull.add_argument("--dest", default=DEFAULT_DEST_DIR, help="Local Obsidian _Handoff directory.")
    pull.add_argument("--tag", default=None, help="Optional 2-5 letter uppercase tag filter.")
    pull.add_argument(
        "--status",
        default="approved",
        choices=["approved", "draft", "implemented", "all"],
        help="Only sync notes matching this frontmatter status (default: approved).",
    )
    pull.add_argument(
        "--include-inbox",
        action="store_true",
        help="Also pull plain-name `_Inbox/` / `projects/*/inbox/` plans and auto-tag via projects.json.",
    )
    pull.add_argument("--registry", default=None, help="Override projects.json registry path.")
    pull.add_argument("--dry-run", action="store_true", help="Validate and report without writing files.")
    pull.add_argument(
        "--doc-check",
        action="store_true",
        help="Run vault_doc_check.py / ecosystem-check after syncing and exit non-zero on issues.",
    )

    snap = subparsers.add_parser("push-snapshot", help="Publish a 1-page Snapshot to remote hub.")
    _add_remote_flags(snap)
    snap.add_argument("--project", required=True, help="Human project name.")
    snap.add_argument("--tag", required=True, help="2-5 letter uppercase project tag.")
    snap.add_argument("--file", required=True, help="Path to local snapshot Markdown file.")
    snap.add_argument("--git-sha", default=None, help="Current commit SHA for frontmatter.")
    snap.add_argument("--dry-run", action="store_true", help="Validate without uploading.")

    run_cmd = subparsers.add_parser("log-run", help="Validate and upload a Colab Run Card JSON.")
    _add_remote_flags(run_cmd)
    run_cmd.add_argument("--file", required=True, help="Path to Run Card JSON file.")
    run_cmd.add_argument("--dry-run", action="store_true", help="Validate without uploading.")

    args = parser.parse_args(argv)
    remote_backend = _build_remote_backend(
        parser,
        bucket=getattr(args, "bucket", None),
        local_hub=getattr(args, "local_hub", None),
        github_repo=getattr(args, "github_repo", None),
        hf_repo=getattr(args, "hf_repo", None),
        branch=getattr(args, "branch", "main"),
        prefix=getattr(args, "prefix", "_Handoff"),
    )

    try:
        if args.command == "pull":
            local_backend = LocalFilesystemBackend(args.dest, create_dirs=not args.dry_run)
            use_inbox = args.include_inbox or remote_backend.backend_name in {"github", "hf"}
            summary = sync_gcs_to_local(
                remote_backend,
                local_backend,
                tag=args.tag,
                status_filter=args.status,
                dry_run=args.dry_run,
                include_inbox=use_inbox,
                registry_path=args.registry,
            )
            if args.doc_check and not args.dry_run:
                dirs_to_check = summary.get("touched_handoff_dirs") or [args.dest]
                checks: list[tuple[str, int, str]] = []
                first_bad_code = 0
                for d in dirs_to_check:
                    code, doc_out = run_vault_doc_check(d)
                    checks.append((d, code, doc_out))
                    if code != 0 and first_bad_code == 0:
                        first_bad_code = code
                if len(checks) == 1:
                    summary["doc_check"] = checks[0][2]
                else:
                    summary["doc_check"] = {d: out for d, _c, out in checks}
                print(json.dumps(summary, indent=2))
                if first_bad_code != 0:
                    return first_bad_code
            else:
                print(json.dumps(summary, indent=2))
            if summary["rejected"]:
                return 2
            return 0

        if args.command == "push-snapshot":
            with open(os.path.expanduser(args.file), encoding="utf-8") as fh:
                content = fh.read()
            snap_res = push_snapshot(
                remote_backend,
                project=args.project,
                tag=args.tag,
                content=content,
                git_sha=args.git_sha,
                dry_run=args.dry_run,
            )
            print(json.dumps(snap_res, indent=2))
            return 0

        if args.command == "log-run":
            with open(os.path.expanduser(args.file), encoding="utf-8") as fh:
                payload = json.load(fh)
            run_res = log_run_card(remote_backend, payload, dry_run=args.dry_run)
            print(json.dumps(run_res, indent=2))
            return 0
    except (LintError, OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
