"""Sync _Handoff notes, auto-tag _Inbox plans, push snapshots, and log Colab Run Cards."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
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
    classify_inbox_consumer,
    ensure_snapshot_frontmatter,
    parse_frontmatter_fields,
    slugify_segment,
    validate_content,
    validate_filename,
    validate_hub_tree,
    validate_inbox_filename,
    validate_run_card,
    validate_snapshot_content,
    validate_tag,
)
from .git_backends import (
    ConcurrentArchiveConflictError,
    GitHubRepoBackend,
    HFDatasetBackend,
)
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
    if not tag:
        return None

    vault = str(entry.get("vault") or "").strip()
    raw_handoff_dir = str(entry.get("handoff_dir") or "").strip()
    is_no_obsidian = (entry.get("obsidian_enabled") is False) or (not vault and bool(raw_handoff_dir))

    if is_no_obsidian:
        repo = str(entry.get("repo") or "").strip()
        if not repo:
            return None
        resolved_repo = os.path.realpath(os.path.expanduser(repo))
        if not os.path.isdir(resolved_repo):
            return None
        if raw_handoff_dir:
            expanded_hd = os.path.expanduser(raw_handoff_dir)
            resolved_hd = (
                os.path.realpath(expanded_hd)
                if os.path.isabs(expanded_hd)
                else os.path.realpath(os.path.join(resolved_repo, expanded_hd))
            )
        else:
            resolved_hd = os.path.realpath(os.path.join(resolved_repo, ".handoff"))
        if (os.path.exists(resolved_hd) or os.path.islink(resolved_hd)) and not os.path.isdir(resolved_hd):
            return None
        return {
            **entry,
            "tag": tag,
            "obsidian_enabled": False,
            "resolved_handoff_dir": resolved_hd,
        }

    folder = str(entry.get("folder") or "").strip()
    if not folder or not vault:
        return None
    if not (os.path.isdir(folder) and os.path.isdir(vault)):
        return None
    return {
        **entry,
        "tag": tag,
        "obsidian_enabled": True,
        "resolved_handoff_dir": os.path.realpath(os.path.join(vault, "_Handoff")),
    }


def sync_gcs_to_local(
    gcs_backend: StorageBackend,
    local_backend: LocalFilesystemBackend,
    *,
    tag: str | None = None,
    status_filter: str = "approved",
    dry_run: bool = False,
    include_inbox: bool = False,
    registry_path: str | None = None,
    consumer: str = "antigravity",
    prelisted_inbox: list[str] | None = None,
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
    result["skipped_delegated"] = []
    result["skipped_concurrent"] = []
    result["landed_details"] = []
    touched_plain_dirs: list[str] = []

    registry = load_project_registry(registry_path)
    inbox_candidates = (
        list(prelisted_inbox) if prelisted_inbox is not None else gcs_backend.list_inbox_plans()
    )
    for inbox_name in inbox_candidates:
        try:
            proj_slug, title_slug = validate_inbox_filename(inbox_name)
            content = gcs_backend.read_inbox_plan(inbox_name)
        except FileNotFoundError as exc:
            result["skipped_concurrent"].append({"filename": f"_Inbox/{inbox_name}", "reason": str(exc)})
            continue
        except LintError as exc:
            result["rejected"].append({"filename": f"_Inbox/{inbox_name}", "reason": str(exc)})
            continue

        fm_fields = parse_frontmatter_fields(content)
        owner = classify_inbox_consumer(fm_fields)
        if owner != consumer:
            result["skipped_delegated"].append(
                {"filename": f"_Inbox/{inbox_name}", "consumer": owner}
            )
            continue

        try:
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

        project_display = fm_fields.get("project", proj_slug)
        matched = _resolve_registry_entry(registry, proj_slug, project_display)
        if matched is None:
            result["unmatched_projects"].append(
                {
                    "filename": f"_Inbox/{inbox_name}",
                    "project_slug": proj_slug,
                    "project": project_display,
                    "hint": "Run ecosystem-init --from-inbox <plan_file> --tag <TAG> --vault <VAULT> (or --no-obsidian)",
                }
            )
            continue

        matched_tag = matched["tag"]
        if tag_filter and matched_tag != tag_filter:
            continue

        obsidian_enabled = bool(matched.get("obsidian_enabled", True))
        target_name = validate_filename(f"{matched_tag} plan - {title_slug}.md")
        matched_handoff_dir = matched["resolved_handoff_dir"]
        if not dry_run and matched_handoff_dir not in touched_handoff_dirs:
            touched_handoff_dirs.append(matched_handoff_dir)
        if not dry_run and not obsidian_enabled and matched_handoff_dir not in touched_plain_dirs:
            touched_plain_dirs.append(matched_handoff_dir)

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

        changed_local = existing_local != content
        if not dry_run:
            assert target_backend is not None
            if existing_local is not None and changed_local:
                archived_local = target_backend.archive_note(target_name)
                result["archived_previous"].append(archived_local)
            if changed_local:
                target_backend.save_note(target_name, content)
            try:
                archived_remote = gcs_backend.archive_inbox_plan(inbox_name)
            except ConcurrentArchiveConflictError as exc:
                result["skipped_concurrent"].append({"filename": f"_Inbox/{inbox_name}", "reason": str(exc)})
                continue
            result["inbox_archived"].append(archived_remote)

        result["inbox_auto_tagged"].append(
            {"from": f"_Inbox/{inbox_name}", "to": target_name, "tag": matched_tag}
        )
        result["landed_details"].append(
            {
                "from": f"_Inbox/{inbox_name}",
                "to": target_name,
                "tag": matched_tag,
                "project_slug": proj_slug,
                "dest_dir": matched_handoff_dir,
                "path": os.path.join(matched_handoff_dir, target_name),
                "repo": str(matched.get("repo") or ""),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "changed": changed_local,
                "obsidian_enabled": obsidian_enabled,
            }
        )

    result["touched_handoff_dirs"] = touched_handoff_dirs
    result["touched_plain_dirs"] = touched_plain_dirs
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


def _run_doc_check_cmd(cmd: list[str], fail_msg: str) -> tuple[int, str]:
    """Execute a vault/folder doc-check subprocess with a hard 30s timeout."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 1, "doc check timed out after 30s."
    except OSError as exc:
        return 1, f"doc check failed to launch: {exc}"
    output = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or "NEEDS A LOOK" in output:
        return 1, output or fail_msg
    return 0, output


def run_vault_doc_check(
    dest_dir: str,
    script_path: str = DEFAULT_DOC_CHECK_SCRIPT,
    *,
    plain_folder: bool = False,
) -> tuple[int, str]:
    """Run VAULT_DOC_CHECK_SCRIPT or portable ecosystem-check against dest_dir (fail-closed)."""
    real_dest = os.path.realpath(dest_dir)
    if plain_folder:
        ecosystem_check_bin = _find_ecosystem_check_bin()
        if ecosystem_check_bin:
            return _run_doc_check_cmd(
                [ecosystem_check_bin, "--plain-folder", real_dest],
                "ecosystem-check --plain-folder failed.",
            )
        return (
            1,
            "Plain-folder check failed: ecosystem-check was not found "
            "(run scripts/install.py or install ecosystem-init).",
        )

    if script_path and os.path.isfile(script_path):
        return _run_doc_check_cmd(
            [sys.executable, "-B", script_path, "--folder", real_dest, "--log", "none"],
            "vault_doc_check script failed.",
        )

    ecosystem_check_bin = _find_ecosystem_check_bin()
    if ecosystem_check_bin:
        vault_root = os.path.dirname(real_dest)
        return _run_doc_check_cmd(
            [ecosystem_check_bin, "--vault", vault_root, "--folder", real_dest],
            "ecosystem-check failed.",
        )

    return (
        1,
        "Doc check failed: neither VAULT_DOC_CHECK_SCRIPT nor ecosystem-check was found "
        "(run scripts/install.py or install ecosystem-init).",
    )


def list_remote_inbox(
    remote_backend: StorageBackend,
    *,
    project_slug: str | None = None,
    status_filter: str = "all",
    consumer_filter: str = "all",
) -> list[dict[str, Any]]:
    """Read-only listing of remote Hub inbox items with frontmatter status & consumer classification."""
    norm_status = status_filter.strip().lower()
    norm_consumer = consumer_filter.strip().lower()
    target_slug = slugify_segment(project_slug, "project_slug") if project_slug else None
    items: list[dict[str, Any]] = []

    raw_names = (
        remote_backend.list_inbox_plans(target_slug)
        if hasattr(remote_backend, "_list_repo_files") and target_slug
        else remote_backend.list_inbox_plans()
    )
    for inbox_name in raw_names:
        try:
            slug, _title_slug = validate_inbox_filename(inbox_name)
            if target_slug and slug != target_slug:
                continue
            content = remote_backend.read_inbox_plan(inbox_name)
        except (LintError, FileNotFoundError):
            continue
        fm = parse_frontmatter_fields(content)
        fm_lc = {k.strip().lower(): v for k, v in fm.items()}
        status_val = fm_lc.get("status", "").strip().lower() or "missing"
        consumer_val = classify_inbox_consumer(fm_lc)
        if norm_status != "all" and status_val != norm_status:
            continue
        if norm_consumer != "all" and consumer_val != norm_consumer:
            continue
        items.append(
            {
                "filename": inbox_name,
                "project_slug": slug,
                "project": fm_lc.get("project", slug),
                "title": fm_lc.get("title", ""),
                "status": status_val,
                "consumer": consumer_val,
                "target_bot": fm_lc.get("target_bot", ""),
                "runner": fm_lc.get("runner", ""),
                "updated": fm_lc.get("updated", ""),
            }
        )
    return items


def read_remote_inbox(
    remote_backend: StorageBackend,
    *,
    project_slug: str,
    filename: str | None = None,
    latest: bool = False,
) -> dict[str, Any]:
    """Read-only fetch of one Hub inbox Markdown file by name or `--latest`."""
    valid_slug = slugify_segment(project_slug, "project_slug")
    raw_names = (
        remote_backend.list_inbox_plans(valid_slug)
        if hasattr(remote_backend, "_list_repo_files")
        else remote_backend.list_inbox_plans()
    )
    candidates: list[str] = []
    for name in raw_names:
        try:
            slug, _title = validate_inbox_filename(name)
        except LintError:
            continue
        if slug == valid_slug:
            candidates.append(name)
    if not candidates:
        raise FileNotFoundError(f"No inbox plans found for project '{valid_slug}'.")

    chosen: str | None = None
    if filename:
        raw_req = filename.strip()
        if raw_req in candidates:
            chosen = raw_req
        else:
            req_stem = Path(raw_req).stem.lower()
            for cand in candidates:
                _s, cand_title = validate_inbox_filename(cand)
                if cand_title == req_stem or cand.endswith(f"__{req_stem}.md"):
                    chosen = cand
                    break
            if chosen is None and hasattr(remote_backend, "_inbox_paths"):
                for cand, remote_path in remote_backend._inbox_paths.items():
                    if validate_inbox_filename(cand)[0] == valid_slug and remote_path.rsplit("/", 1)[-1] == raw_req:
                        chosen = cand
                        break
        if chosen is None:
            raise FileNotFoundError(f"Inbox plan '{filename}' not found for project '{valid_slug}'.")
    elif latest:
        # Sort by embedded -YYYYMMDD-HHMM(-SS) suffix descending, fallback to name descending.
        def _sort_key(cand: str) -> tuple[str, str]:
            m = re.search(r"-(\d{8}-\d{4}(?:-\d{2})?)\.md$", cand)
            return (m.group(1) if m else "", cand)

        chosen = sorted(candidates, key=_sort_key, reverse=True)[0]
    else:
        raise ValueError("Specify either --file <name> or --latest.")

    content = remote_backend.read_inbox_plan(chosen)
    fm = parse_frontmatter_fields(content)
    return {
        "filename": chosen,
        "project_slug": valid_slug,
        "consumer": classify_inbox_consumer(fm),
        "frontmatter": fm,
        "content": content,
    }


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

    list_cmd = subparsers.add_parser("list-inbox", help="Read-only listing of remote Hub inbox items.")
    _add_remote_flags(list_cmd)
    list_cmd.add_argument("--prefix", default="_Handoff", help="Remote GCS prefix (default: _Handoff).")
    list_cmd.add_argument("--project", default=None, help="Optional project slug filter.")
    list_cmd.add_argument("--status", default="all", help="Filter status (default: all).")
    list_cmd.add_argument(
        "--consumer",
        default="all",
        choices=["all", "antigravity", "bcb", "manual", "skip_loop"],
        help="Filter classified consumer (default: all).",
    )

    read_cmd = subparsers.add_parser("read-inbox", help="Read-only fetch of one Hub inbox item.")
    _add_remote_flags(read_cmd)
    read_cmd.add_argument("--prefix", default="_Handoff", help="Remote GCS prefix (default: _Handoff).")
    read_cmd.add_argument("--project", required=True, help="Target project slug.")
    read_cmd.add_argument("--file", default=None, help="Inbox filename or title slug.")
    read_cmd.add_argument("--latest", action="store_true", help="Read the latest plan by datetime suffix.")

    lint_cmd = subparsers.add_parser("lint-hub", help="Read-only lint check on a Hub repository working tree.")
    lint_cmd.add_argument("--hub-root", default=".", help="Path to Hub root directory containing projects/ (default: .).")

    auto_cmd = subparsers.add_parser("auto-pull", help="Zero-token cross-platform Hub poller with optional Mode 2 wake.")
    auto_cmd.add_argument("--wake", default="none", choices=["none", "review"], help="Wake mode: none (Mode 1) or review (Mode 2).")
    auto_cmd.add_argument("--registry", default=None, help="Override projects.json registry path.")
    auto_cmd.add_argument("--state-dir", default=None, help="Override state directory for locks/ETags/audit JSONL.")
    auto_cmd.add_argument("--dry-run", action="store_true", help="Check hubs without writing files or waking Antigravity.")
    auto_cmd.add_argument("--allow-public-hub", action="store_true", help="Allow polling non-private GitHub repos (testing only).")

    sched_cmd = subparsers.add_parser("render-schedule", help="Render or install cross-platform Mode 1/2 schedules.")
    sched_cmd.add_argument(
        "--target",
        required=True,
        choices=["antigravity-sidecar", "systemd", "launchd", "windows-task"],
        help="Scheduler target platform or Antigravity sidecar.",
    )
    sched_cmd.add_argument("--wake", default="none", choices=["none", "review"], help="Mode 1 (none) or Mode 2 (review).")
    sched_cmd.add_argument("--interval-minutes", type=int, default=5, help="Poll interval in minutes (1-59, default: 5).")
    sched_cmd.add_argument("--tz", default=None, help="Override IANA timezone for sidecar CRON_TZ.")
    sched_cmd.add_argument("--install", action="store_true", help="Write rendered files to target user directory (never auto-enables).")
    sched_cmd.add_argument("--config-dir", default=None, help="Override Antigravity config dir (~/.gemini/config).")
    sched_cmd.add_argument("--registry", default=None, help="Override projects.json registry path.")
    sched_cmd.add_argument("--dry-run", action="store_true", help="Print rendered files without writing.")

    args = parser.parse_args(argv)

    if args.command == "lint-hub":
        lint_res = validate_hub_tree(args.hub_root)
        print(json.dumps(lint_res, indent=2))
        return 0 if lint_res["ok"] else 1

    if args.command == "auto-pull":
        from .auto_handoff import run_auto_pull

        try:
            auto_res = run_auto_pull(
                wake=args.wake,
                registry_path=args.registry,
                state_dir=args.state_dir,
                dry_run=args.dry_run,
                allow_public_hub=args.allow_public_hub,
            )
            print(json.dumps(auto_res, indent=2))
            return 0 if auto_res.get("ok", True) else 1
        except (LintError, OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if args.command == "render-schedule":
        from .auto_handoff import render_auto_handoff_schedule

        try:
            sched_res = render_auto_handoff_schedule(
                target=args.target,
                wake=args.wake,
                interval_minutes=args.interval_minutes,
                tz_name=args.tz,
                install=args.install,
                config_dir=args.config_dir,
                registry_path=args.registry,
                dry_run=args.dry_run,
            )
            print(json.dumps(sched_res, indent=2))
            return 0
        except (LintError, OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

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
                plain_set = set(summary.get("touched_plain_dirs") or [])
                checks: list[tuple[str, int, str]] = []
                first_bad_code = 0
                for d in dirs_to_check:
                    code, doc_out = (
                        run_vault_doc_check(d, plain_folder=True)
                        if d in plain_set
                        else run_vault_doc_check(d)
                    )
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

        if args.command == "list-inbox":
            items = list_remote_inbox(
                remote_backend,
                project_slug=args.project,
                status_filter=args.status,
                consumer_filter=args.consumer,
            )
            print(json.dumps({"items": items}, indent=2))
            return 0

        if args.command == "read-inbox":
            try:
                item = read_remote_inbox(
                    remote_backend,
                    project_slug=args.project,
                    filename=args.file,
                    latest=args.latest,
                )
            except FileNotFoundError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            print(json.dumps(item, indent=2))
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
