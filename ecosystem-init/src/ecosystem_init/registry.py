"""Local project registry (`projects.json`) for deterministic v2 auto-tagging."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from ecosystem_init.checker import MODEL_RE, SECRET_PATTERNS

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TAG_RE = re.compile(r"^[A-Z]{2,5}$")
HUB_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
LINE_SEP_RE = re.compile(r"[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
VALID_HANDOFF_MODES = frozenset(
    {"1A-github", "1A-hf", "1A-cloudrun", "1A-local", "1A-workers", "1B"}
)
VALID_EXECUTION_MODES = frozenset({"review", "auto_branch"})
VALID_RUNNER_PROFILES = frozenset({"agy", "custom_cli"})
BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]{1,80}$")
GIT_HUB_HANDOFF_MODES = frozenset({"1A-github", "1A-hf"})
PRUNE_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"})


class RegistryError(ValueError):
    """Raised when registry data or project slug inputs are invalid."""


def default_registry_path(explicit_path: str | Path | None = None) -> Path:
    """Resolve registry path from explicit arg, ECOSYSTEM_REGISTRY_PATH, or ~/.config default."""
    if explicit_path is not None and str(explicit_path).strip():
        return Path(explicit_path).expanduser().resolve()
    env_path = os.environ.get("ECOSYSTEM_REGISTRY_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return (Path.home() / ".config" / "google-ecosystem" / "projects.json").resolve()


def slugify_project(name: str) -> str:
    """Convert a project name into a safe lowercase hyphenated slug."""
    if not isinstance(name, str) or not name.strip():
        raise RegistryError("Project name must be a non-empty string.")
    if "\x00" in name or "/" in name or "\\" in name or ".." in name:
        raise RegistryError("Project name must not contain path separators or '..'.")
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if not slug or slug == "old" or not SLUG_RE.fullmatch(slug):
        raise RegistryError(f"Project name '{name}' does not produce a valid slug.")
    return slug


def derive_project_tag(project_name: str) -> str:
    """Deterministically derive a 2-5 uppercase ASCII letter tag from project initials."""
    clean = _validate_safe_text(project_name, "project_name")
    tokens = re.findall(r"[A-Za-z0-9]+", clean)
    words = [chunk for tok in tokens if (chunk := re.sub(r"[^A-Za-z]", "", tok).upper())]
    if len(words) >= 2:
        tag = "".join(w[0] for w in words[:4])
    elif len(words) == 1 and len(words[0]) >= 2:
        tag = words[0][:3] if len(words[0]) >= 3 else words[0][:2]
    else:
        tag = ("".join(words) + "PR")[:2]
    if not TAG_RE.fullmatch(tag):
        raise RegistryError(f"Unable to derive a valid 2-5 letter tag from '{project_name}'.")
    return tag


def _resolve_plain_handoff_dir(repo_dir: Path, handoff_dir: str | Path | None = None) -> Path:
    """Resolve plain-folder handoff directory (default `<repo>/.handoff`) without creating files."""
    if handoff_dir is None or (isinstance(handoff_dir, str) and not handoff_dir.strip()):
        resolved = (repo_dir / ".handoff").resolve()
    else:
        raw = str(handoff_dir)
        if "\x00" in raw or LINE_SEP_RE.search(raw):
            raise RegistryError("handoff_dir must not contain NUL bytes or line breaks.")
        candidate = Path(handoff_dir).expanduser()
        if not candidate.is_absolute():
            candidate = repo_dir / candidate
        resolved = candidate.resolve()
    if (resolved.exists() or resolved.is_symlink()) and not resolved.is_dir():
        raise RegistryError(f"Handoff directory path exists and is not a directory: {resolved}")
    return resolved


def load_registry(path: str | Path | None = None) -> dict[str, Any]:
    """Load `projects.json` or return an empty v1 structure if not yet created."""
    reg_path = default_registry_path(path)
    if not reg_path.exists():
        return {"version": 1, "projects": {}}
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegistryError(f"Failed to read project registry at {reg_path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("projects", {}), dict):
        raise RegistryError(f"Invalid project registry structure at {reg_path}.")
    data.setdefault("version", 1)
    data.setdefault("projects", {})
    return data


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".projects-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _validate_safe_text(
    value: str,
    field_name: str,
    *,
    check_model_words: bool = True,
) -> str:
    if not isinstance(value, str):
        raise RegistryError(f"{field_name} must be a string.")
    if LINE_SEP_RE.search(value):
        raise RegistryError(f"{field_name} must not contain line breaks or Unicode line separators.")
    clean = value.strip()
    if not clean:
        raise RegistryError(f"{field_name} must be a non-empty string.")
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(clean):
            raise RegistryError(f"Rejected {field_name}: detected possible secret ({label}).")
    if check_model_words:
        match = MODEL_RE.search(clean)
        if match:
            raise RegistryError(
                f"Rejected {field_name}: AI vendor/model name '{match.group(0)}' is not allowed."
            )
    return clean


def _validate_hub_repo(hub_repo: str | None) -> str | None:
    if hub_repo is None:
        return None
    if not isinstance(hub_repo, str):
        raise RegistryError("hub_repo must be a string.")
    if LINE_SEP_RE.search(hub_repo):
        raise RegistryError("hub_repo must not contain line breaks or Unicode line separators.")
    clean = hub_repo.strip()
    if not clean:
        return None
    if ".." in clean or not HUB_REPO_RE.fullmatch(clean):
        raise RegistryError("hub_repo must match '<owner>/<repo>' without '..' segments.")
    return _validate_safe_text(clean, "hub_repo")


def _validate_handoff_config(
    handoff_mode: str | None,
    hub_repo: str | None,
    *,
    require_mode: bool = False,
) -> tuple[str | None, str | None]:
    clean_mode: str | None = None
    if handoff_mode is not None:
        if not isinstance(handoff_mode, str):
            raise RegistryError("handoff_mode must be a string.")
        if LINE_SEP_RE.search(handoff_mode):
            raise RegistryError("handoff_mode must not contain line breaks or Unicode line separators.")
        clean_mode = handoff_mode.strip() or None
    if require_mode and clean_mode is None:
        raise RegistryError(f"handoff_mode must be one of {sorted(VALID_HANDOFF_MODES)}.")
    if clean_mode is not None and clean_mode not in VALID_HANDOFF_MODES:
        raise RegistryError(f"handoff_mode must be one of {sorted(VALID_HANDOFF_MODES)}.")

    clean_hub = _validate_hub_repo(hub_repo)
    if clean_mode in GIT_HUB_HANDOFF_MODES and not clean_hub:
        raise RegistryError(f"hub_repo is required when handoff_mode is '{clean_mode}'.")
    if clean_hub and clean_mode not in GIT_HUB_HANDOFF_MODES:
        raise RegistryError("hub_repo is only allowed when handoff_mode is '1A-github' or '1A-hf'.")
    return clean_mode, clean_hub


def _build_project_record(
    *,
    project_name: str,
    tag: str,
    repo_dir: str | Path,
    vault_root: str | Path | None = None,
    vault_project_dir: str | Path | None = None,
    obsidian_enabled: bool = True,
    handoff_dir: str | Path | None = None,
    handoff_mode: str | None = None,
    hub_repo: str | None = None,
    notebook_id: str | None = None,
    alias_of: str | None = None,
    execution_mode: str | None = None,
    base_branch: str | None = None,
    runner_profile: str | None = None,
    custom_runner_argv: list[str] | None = None,
    test_command: list[str] | None = None,
    build_timeout_seconds: int | None = None,
) -> dict[str, Any]:
    clean_project = _validate_safe_text(project_name, "project_name")
    clean_tag = tag.strip().upper()
    if not TAG_RE.fullmatch(clean_tag):
        raise RegistryError("tag must match ^[A-Z]{2,5}$.")

    clean_mode, clean_hub_repo = _validate_handoff_config(
        handoff_mode, hub_repo, require_mode=False
    )

    resolved_repo = Path(repo_dir).expanduser().resolve()
    if obsidian_enabled:
        if vault_root is None or vault_project_dir is None:
            raise RegistryError("vault_root and vault_project_dir are required when obsidian_enabled=True.")
        vault_val: str | None = str(Path(vault_root).expanduser().resolve())
        folder_val: str | None = str(Path(vault_project_dir).expanduser().resolve())
        handoff_dir_val: str | None = None
    else:
        if handoff_dir is None:
            raise RegistryError("handoff_dir is required when obsidian_enabled=False.")
        vault_val = None
        folder_val = None
        handoff_dir_val = str(Path(handoff_dir).expanduser().resolve())

    record: dict[str, Any] = {
        "project": clean_project,
        "tag": clean_tag,
        "repo": str(resolved_repo),
        "obsidian_enabled": bool(obsidian_enabled),
        "vault": vault_val,
        "folder": folder_val,
        "notebook_id": notebook_id,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if handoff_dir_val is not None:
        record["handoff_dir"] = handoff_dir_val
    if clean_mode:
        record["handoff_mode"] = clean_mode
    if clean_hub_repo:
        record["hub_repo"] = clean_hub_repo
    clean_alias_of = alias_of.strip() if isinstance(alias_of, str) and alias_of.strip() else None
    if clean_alias_of:
        record["alias_of"] = clean_alias_of
    if execution_mode is not None:
        clean_exec = str(execution_mode).strip()
        if clean_exec not in VALID_EXECUTION_MODES:
            raise RegistryError(f"execution_mode must be one of {sorted(VALID_EXECUTION_MODES)}.")
        record["execution_mode"] = clean_exec
    if base_branch is not None:
        clean_branch = str(base_branch).strip()
        if not BRANCH_NAME_RE.fullmatch(clean_branch) or ".." in clean_branch:
            raise RegistryError(f"Invalid base_branch '{base_branch}'.")
        record["base_branch"] = clean_branch
    if runner_profile is not None:
        clean_runner = str(runner_profile).strip()
        if clean_runner not in VALID_RUNNER_PROFILES:
            raise RegistryError(f"runner_profile must be one of {sorted(VALID_RUNNER_PROFILES)}.")
        record["runner_profile"] = clean_runner
    if custom_runner_argv is not None:
        if not isinstance(custom_runner_argv, list) or not all(
            isinstance(a, str) and a.strip() for a in custom_runner_argv
        ):
            raise RegistryError("custom_runner_argv must be a list of non-empty strings.")
        record["custom_runner_argv"] = list(custom_runner_argv)
    if test_command is not None:
        if not isinstance(test_command, list) or not all(
            isinstance(a, str) and a.strip() for a in test_command
        ):
            raise RegistryError("test_command must be a list of non-empty strings.")
        record["test_command"] = list(test_command)
    if build_timeout_seconds is not None:
        timeout_int = int(build_timeout_seconds)
        if not (60 <= timeout_int <= 7200):
            raise RegistryError("build_timeout_seconds must be between 60 and 7200.")
        record["build_timeout_seconds"] = timeout_int
    return record


def upsert_project_entry(
    *,
    project_name: str,
    tag: str,
    repo_dir: str | Path,
    vault_root: str | Path | None = None,
    vault_project_dir: str | Path | None = None,
    obsidian_enabled: bool = True,
    handoff_dir: str | Path | None = None,
    handoff_mode: str | None = None,
    hub_repo: str | None = None,
    notebook_id: str | None = None,
    alias_of: str | None = None,
    execution_mode: str | None = None,
    base_branch: str | None = None,
    runner_profile: str | None = None,
    custom_runner_argv: list[str] | None = None,
    test_command: list[str] | None = None,
    build_timeout_seconds: int | None = None,
    registry_path: str | Path | None = None,
) -> Path:
    """Insert or update a project record atomically in `projects.json`."""
    slug = slugify_project(project_name)
    reg_path = default_registry_path(registry_path)
    data = load_registry(reg_path)
    data["projects"][slug] = _build_project_record(
        project_name=project_name,
        tag=tag,
        repo_dir=repo_dir,
        vault_root=vault_root,
        vault_project_dir=vault_project_dir,
        obsidian_enabled=obsidian_enabled,
        handoff_dir=handoff_dir,
        handoff_mode=handoff_mode,
        hub_repo=hub_repo,
        notebook_id=notebook_id,
        alias_of=alias_of,
        execution_mode=execution_mode,
        base_branch=base_branch,
        runner_profile=runner_profile,
        custom_runner_argv=custom_runner_argv,
        test_command=test_command,
        build_timeout_seconds=build_timeout_seconds,
    )
    _atomic_write_json(reg_path, data)
    return reg_path


def _resolve_vault_project_folder(
    vault_root: str | Path,
    vault_project_folder: str | None,
    *,
    default_name: str | None = None,
    require_exists: bool = True,
) -> tuple[Path, Path]:
    """Validate `vault_root` and single-segment `vault_project_folder` containment."""
    resolved_vault = Path(vault_root).expanduser().resolve()
    if not resolved_vault.is_dir():
        raise RegistryError(f"Obsidian vault root does not exist: {resolved_vault}")

    raw_folder = vault_project_folder if vault_project_folder is not None else (default_name or "")
    if not isinstance(raw_folder, str) or LINE_SEP_RE.search(raw_folder):
        raise RegistryError("vault_project_folder must be a single folder name.")
    folder_name = raw_folder.strip()
    if (
        not folder_name
        or "\x00" in folder_name
        or "/" in folder_name
        or "\\" in folder_name
        or ".." in folder_name
        or folder_name in {".", ".."}
    ):
        raise RegistryError("vault_project_folder must be a single folder name.")

    candidate = resolved_vault / folder_name
    vault_project_dir = candidate.resolve()
    if vault_project_dir.parent != resolved_vault:
        raise RegistryError(
            f"Obsidian project folder escapes vault root: {vault_project_dir}"
        )
    if require_exists:
        if not vault_project_dir.is_dir():
            raise RegistryError(
                f"Existing Obsidian project folder does not exist inside vault: {vault_project_dir}"
            )
    elif (candidate.exists() or candidate.is_symlink()) and not vault_project_dir.is_dir():
        raise RegistryError(
            f"Obsidian project folder path exists and is not a directory: {vault_project_dir}"
        )
    return resolved_vault, vault_project_dir


def scan_repos_into_registry(
    root_dir: str | Path,
    registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Walk `root_dir` for `.ecosystem.json` manifests and upsert valid projects."""
    resolved_root = Path(root_dir).expanduser().resolve()
    if not resolved_root.is_dir():
        raise RegistryError(f"Scan root directory does not exist: {resolved_root}")

    reg_path = default_registry_path(registry_path)
    registered: list[str] = []
    skipped: list[dict[str, str]] = []

    for walk_root, dirs, files in os.walk(resolved_root):
        dirs[:] = sorted(d for d in dirs if d not in PRUNE_DIRS)
        if ".ecosystem.json" not in files:
            continue
        manifest_path = Path(walk_root) / ".ecosystem.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise RegistryError("Manifest must be a JSON object.")
            raw_project = manifest.get("project_name", "")
            if not isinstance(raw_project, str):
                raise RegistryError("project_name must be a string.")
            project_name = _validate_safe_text(raw_project, "project_name")
            tag_raw = str(manifest.get("tag", "") or "").strip().upper()
            is_no_obsidian = (
                manifest.get("obsidian_enabled") is False
                or (not manifest.get("vault_root") and bool(manifest.get("handoff_dir")))
            )
            resolved_walk_repo = Path(walk_root).expanduser().resolve()
            slug = slugify_project(project_name)

            if is_no_obsidian:
                tag = tag_raw or derive_project_tag(project_name)
                if not TAG_RE.fullmatch(tag):
                    raise RegistryError("Manifest tag must match ^[A-Z]{2,5}$.")
                raw_handoff_dir = manifest.get("handoff_dir")
                resolved_handoff = _resolve_plain_handoff_dir(resolved_walk_repo, raw_handoff_dir)
                resolved_vault = None
                vault_project_dir = None
            else:
                tag = tag_raw
                vault_root = str(manifest.get("vault_root", "") or "").strip()
                vault_folder = str(manifest.get("vault_project_folder", "") or "").strip()
                if not (project_name and tag and vault_root and vault_folder):
                    raise RegistryError("Missing required manifest fields.")
                resolved_vault, vault_project_dir = _resolve_vault_project_folder(
                    vault_root,
                    vault_folder,
                    require_exists=True,
                )
                resolved_handoff = None

            existing_entry = load_registry(reg_path)["projects"].get(slug)
            if isinstance(existing_entry, dict):
                existing_repo = str(existing_entry.get("repo", "")).strip()
                if (
                    existing_repo
                    and Path(existing_repo).expanduser().resolve() != resolved_walk_repo
                ):
                    raise RegistryError(
                        f"Slug '{slug}' is already registered to '{existing_repo}'; "
                        f"refusing overwrite from '{resolved_walk_repo}'."
                    )

            raw_notebook = manifest.get("notebook_id")
            clean_notebook = (
                raw_notebook.strip()
                if isinstance(raw_notebook, str) and raw_notebook.strip()
                else None
            )
            raw_mode = manifest.get("handoff_mode")
            raw_hub = manifest.get("hub_repo")
            clean_mode, clean_hub = _validate_handoff_config(
                raw_mode, raw_hub, require_mode=False
            )
            upsert_project_entry(
                project_name=project_name,
                tag=tag,
                repo_dir=resolved_walk_repo,
                vault_root=resolved_vault,
                vault_project_dir=vault_project_dir,
                obsidian_enabled=not is_no_obsidian,
                handoff_dir=resolved_handoff,
                handoff_mode=clean_mode if clean_hub or (clean_mode and clean_mode != "1B") else None,
                hub_repo=clean_hub,
                notebook_id=clean_notebook,
                registry_path=reg_path,
            )
            registered.append(slug)
        except (OSError, json.JSONDecodeError, RegistryError, ValueError) as exc:
            skipped.append({"manifest": str(manifest_path), "reason": str(exc)})

    return {
        "registry_path": str(reg_path),
        "registered": sorted(set(registered)),
        "skipped": skipped,
    }


def register_existing_project(
    *,
    project_name: str,
    tag: str | None = None,
    repo_dir: str | Path,
    vault_root: str | Path | None = None,
    vault_project_folder: str | None = None,
    no_obsidian: bool = False,
    handoff_dir: str | Path | None = None,
    aliases: list[str] | tuple[str, ...] = (),
    handoff_mode: str | None = None,
    hub_repo: str | None = None,
    notebook_id: str | None = None,
    registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and register an existing live repo + Obsidian or plain handoff folder without touching either."""
    clean_project = _validate_safe_text(project_name, "project_name")
    canonical_slug = slugify_project(clean_project)

    clean_mode, clean_hub_repo = _validate_handoff_config(
        handoff_mode, hub_repo, require_mode=False
    )

    resolved_repo = Path(repo_dir).expanduser().resolve()
    if not resolved_repo.is_dir():
        raise RegistryError(f"Repository directory does not exist: {resolved_repo}")

    if no_obsidian:
        if vault_root is not None or vault_project_folder is not None:
            raise RegistryError("Cannot combine no_obsidian=True with vault_root or vault_project_folder.")
        clean_tag = tag.strip().upper() if isinstance(tag, str) and tag.strip() else derive_project_tag(clean_project)
        if not TAG_RE.fullmatch(clean_tag):
            raise RegistryError("tag must match ^[A-Z]{2,5}$.")
        resolved_handoff = _resolve_plain_handoff_dir(resolved_repo, handoff_dir)
        resolved_vault = None
        vault_project_dir = None
    else:
        if handoff_dir is not None:
            raise RegistryError("handoff_dir is only supported when no_obsidian=True.")
        clean_tag = tag.strip().upper() if isinstance(tag, str) else ""
        if not TAG_RE.fullmatch(clean_tag):
            raise RegistryError("tag must match ^[A-Z]{2,5}$.")
        if vault_root is None:
            raise RegistryError("vault_root is required unless no_obsidian=True.")
        resolved_vault, vault_project_dir = _resolve_vault_project_folder(
            vault_root,
            vault_project_folder,
            default_name=clean_project,
            require_exists=True,
        )
        resolved_handoff = None

    # Validate every alias cleanly before writing anything to projects.json.
    entries_to_register: list[tuple[str, str]] = [(canonical_slug, clean_project)]
    seen_slugs: set[str] = {canonical_slug}
    for raw_alias in aliases:
        if not isinstance(raw_alias, str):
            continue
        if not raw_alias.strip():
            continue
        clean_alias = _validate_safe_text(raw_alias, "alias")
        alias_slug = slugify_project(clean_alias)
        if alias_slug not in seen_slugs:
            seen_slugs.add(alias_slug)
            entries_to_register.append((alias_slug, clean_alias))

    clean_notebook = notebook_id.strip() if isinstance(notebook_id, str) and notebook_id.strip() else None
    reg_path = default_registry_path(registry_path)
    data = load_registry(reg_path)
    for slug, entry_name in entries_to_register:
        data["projects"][slug] = _build_project_record(
            project_name=entry_name,
            tag=clean_tag,
            repo_dir=resolved_repo,
            vault_root=resolved_vault,
            vault_project_dir=vault_project_dir,
            obsidian_enabled=not no_obsidian,
            handoff_dir=resolved_handoff,
            handoff_mode=clean_mode,
            hub_repo=clean_hub_repo,
            notebook_id=clean_notebook,
            alias_of=None if slug == canonical_slug else canonical_slug,
        )
    _atomic_write_json(reg_path, data)

    return {
        "registry_path": str(reg_path),
        "registered_slugs": [slug for slug, _name in entries_to_register],
        "tag": clean_tag,
        "repo": str(resolved_repo),
        "obsidian_enabled": not no_obsidian,
        "vault": str(resolved_vault) if resolved_vault else None,
        "folder": str(vault_project_dir) if vault_project_dir else None,
        "handoff_dir": str(resolved_handoff) if resolved_handoff else None,
        "handoff_mode": clean_mode,
        "hub_repo": clean_hub_repo,
        "notebook_id": clean_notebook,
    }
