"""Per-project .ecosystem.json manifest and Obsidian project folder scaffolder."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
from typing import Any

from ecosystem_init.checker import LINK_TARGET_RE, MODEL_RE, SECRET_PATTERNS
from ecosystem_init.registry import (
    LINE_SEP_RE,
    RegistryError,
    VALID_HANDOFF_MODES,
    _resolve_plain_handoff_dir,
    _resolve_vault_project_folder,
    _validate_handoff_config,
    _validate_safe_text,
    derive_project_tag,
    slugify_project,
    upsert_project_entry,
)

TAG_RE = re.compile(r"^[A-Z]{2,5}$")
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")
VALID_SCHEDULERS = frozenset({"systemd", "antigravity-schedule", "none"})
FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?", re.S)
FRONTMATTER_LINE_SPLIT_RE = re.compile(r"\r?\n")
MAX_INBOX_BYTES = 200 * 1024


class EcosystemConfigError(ValueError):
    """Raised when per-project inputs fail validation or overwrite rules."""


class CollisionError(EcosystemConfigError):
    """Raised when a target note basename already exists anywhere in the Obsidian vault."""


@dataclass(frozen=True)
class InitResult:
    """Result summary produced by init_project."""

    manifest_path: Path
    vault_project_dir: Path | None
    handoff_old_dir: Path
    created_files: tuple[Path, ...]
    registry_path: Path | None = None
    handoff_dir: Path | None = None
    obsidian_enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_path": str(self.manifest_path),
            "vault_project_dir": str(self.vault_project_dir) if self.vault_project_dir else None,
            "handoff_old_dir": str(self.handoff_old_dir),
            "handoff_dir": str(self.handoff_dir) if self.handoff_dir else None,
            "obsidian_enabled": self.obsidian_enabled,
            "created_files": [str(p) for p in self.created_files],
            "registry_path": str(self.registry_path) if self.registry_path else None,
        }


def _default_now() -> datetime:
    return datetime.now().astimezone()


def _scan_existing_note_stems(vault_root: Path) -> dict[str, Path]:
    """Return case-folded stem -> path mapping for all markdown notes in vault_root."""
    existing: dict[str, Path] = {}
    if not vault_root.exists():
        return existing
    for root, dirs, files in os.walk(vault_root):
        dirs[:] = [d for d in dirs if d not in {".obsidian", ".trash"}]
        for fname in files:
            if not fname.endswith(".md"):
                continue
            stem = Path(fname).stem.casefold()
            existing.setdefault(stem, Path(root) / fname)
    return existing


def _validate_inputs(
    project_name: str,
    tag: str,
    handoff_mode: str,
    hygiene_scheduler: str,
    *,
    hub_repo: str | None = None,
) -> tuple[str, str, str | None]:
    try:
        clean_project = _validate_safe_text(project_name, "project_name")
    except RegistryError as exc:
        raise EcosystemConfigError(str(exc)) from exc
    if not PROJECT_NAME_RE.fullmatch(clean_project):
        raise EcosystemConfigError(
            "project_name must be non-empty and use only letters, digits, spaces, '.', '_', or '-'."
        )
    clean_tag = tag.strip().upper()
    if not TAG_RE.fullmatch(clean_tag):
        raise EcosystemConfigError("tag must match ^[A-Z]{2,5}$ (e.g., GE, BP, ML).")
    try:
        _clean_mode, clean_hub_repo = _validate_handoff_config(
            handoff_mode, hub_repo, require_mode=True
        )
    except RegistryError as exc:
        raise EcosystemConfigError(str(exc)) from exc
    if hygiene_scheduler not in VALID_SCHEDULERS:
        raise EcosystemConfigError(
            f"hygiene_scheduler must be one of {sorted(VALID_SCHEDULERS)}."
        )
    return clean_project, clean_tag, clean_hub_repo


def _build_note_contents(
    *,
    project_name: str,
    tag: str,
    repo_dir: Path,
    manifest_path: Path,
    handoff_mode: str,
    handoff_bucket: str | None,
    hub_repo: str | None,
    drive_handoff_folder: str,
    gcp_project_id: str | None,
    notebook_id: str | None,
    hygiene_scheduler: str,
    now: datetime,
) -> dict[Path, str]:
    day_str = now.strftime("%Y-%m-%d")
    hm_str = now.strftime("%Y-%m-%d %H:%M")
    ym_str = now.strftime("%Y-%m")
    day_name = now.strftime("%A")

    repo_uri = repo_dir.as_uri()
    manifest_uri = manifest_path.as_uri()

    files: dict[Path, str] = {}

    files[Path(f"{tag} Start here.md")] = (
        f"# {tag} Start here\n\n"
        f"Goal: Track plans, runs, decisions, guides, and lessons for **{project_name}**.\n\n"
        f"Definition of done: Deliverables verified end to end and synced cleanly across Vault, Git, and Drive.\n\n"
        f"Where things stand ({hm_str}):\n"
        f"- Initialized project manifest at [.ecosystem.json]({manifest_uri}) and Obsidian scaffold (`{tag}`).\n"
        f"- Next: capture project goals in [[Record - {project_name}]] and add work plans via `_Handoff/`.\n\n"
        f"## Links\n"
        f"- [[Record - {project_name}]] — master status, scoreboard, timeline, decisions, and money\n"
        f"- [[{tag} guides index]] — manuals, runbooks, and how-to guides\n"
        f"- [[{tag} diary index]] — daily milestones (newest first)\n"
        f"- [[{tag} lessons index]] — rules and traps learned\n"
        f"- [[{tag} decisions {ym_str}]] — owner decisions with dates\n"
        f"- [[{tag} Files map]] — real files and folders outside the vault\n"
        f"- [[{tag} Tools and access]] — configured hubs, buckets, and CLIs (names only, zero secrets)\n"
        f"- [[{tag} template - work item]] — checklist for each work item\n"
        f"- [[{tag} template - guide]] — checklist for each guide or manual\n"
    )

    files[Path(f"Record - {project_name}.md")] = (
        f"# Record: {project_name}\n\n"
        f"> **Status card** (updated {hm_str})\n"
        f"> - **Goal:** Deliver {project_name} with synced plans (Vault), code (GitHub), and heavy assets (Drive).\n"
        f"> - **Done means:** Project milestones verified and documented with exact sources.\n"
        f"> - **Now:** Initialized project scaffold (`{tag}`) and manifest (`.ecosystem.json`).\n"
        f"> - **Next:** Confirm scope and create the first work item or guide.\n"
        f"> - **Blockers:** None.\n"
        f"> - **Money:** Not tracked yet.\n\n"
        f"## 1. What this project is\n"
        f"Project workspace for **{project_name}** (`{tag}`), linked to repository [{repo_dir.name}]({repo_uri}). See [[{tag} Start here]] and [[{tag} Files map]].\n\n"
        f"## 2. Goal and definition of done\n"
        f"- Initialized on {day_str}; fill in owner goal statement and acceptance bar here.\n\n"
        f"## 3. How we do the work\n"
        f"1. Draft architecture or plans and sync approved plans into `_Handoff/` (`handoff_mode: {handoff_mode}`).\n"
        f"2. Log work items using [[{tag} template - work item]] and guides using [[{tag} template - guide]].\n"
        f"3. Keep [[{tag} Files map]] linked with `file://` URIs (never copy code into the vault).\n"
        f"4. Verify links and hygiene with `ecosystem-check`.\n\n"
        f"## 4. Scoreboard\n"
        f"| Item | What changed | Result | Verdict | Date | Source |\n"
        f"|---|---|---|---|---|---|\n"
        f"| Project init | Generated `.ecosystem.json` and `{tag}` Obsidian folder | Ready | PASS | {day_str} | [.ecosystem.json]({manifest_uri}) |\n\n"
        f"## 5. Timeline\n"
        f"- {hm_str} — Initialized `{tag}` Obsidian scaffold and [.ecosystem.json]({manifest_uri}) (`handoff_mode: {handoff_mode}`).\n\n"
        f"## 6. Decisions\n"
        f"See [[{tag} decisions {ym_str}]].\n\n"
        f"## 7. Lessons\n"
        f"See [[{tag} lessons index]].\n\n"
        f"## 8. Money, accounts and machines\n"
        f"- **Repository:** [{repo_dir.name}]({repo_uri})\n"
        f"- **Handoff mode:** `{handoff_mode}` (Drive folder `{drive_handoff_folder}`, GCS bucket `{handoff_bucket or 'unset'}`)\n"
        f"- **GCP project:** `{gcp_project_id or 'unset'}` | **Notebook ID:** `{notebook_id or 'unset'}` | **Hygiene scheduler:** `{hygiene_scheduler}`\n\n"
        f"## 9. Open questions / not verified\n"
        f"- Add project-specific deliverables and open questions.\n\n"
        f"## 10. Superseded\n"
        f"| Date found | Old claim | New claim | Why | Source |\n"
        f"|---|---|---|---|---|\n\n"
        f"## 11. Sources index\n"
        f"| File | What it holds | Dates |\n"
        f"|---|---|---|\n"
        f"| [.ecosystem.json]({manifest_uri}) | Per-project hub manifest | {day_str} |\n"
        f"| [[{tag} guides index]] | Operational guides and manuals | {day_str} |\n\n"
        f"## Change log\n"
        f"| Date | What changed in this record | Who | Source |\n"
        f"|---|---|---|---|\n"
        f"| {hm_str} | Initial project record created by `ecosystem-init` | The builder | [.ecosystem.json]({manifest_uri}) |\n"
    )

    files[Path("Diary") / f"{tag} diary index.md"] = (
        f"# {tag} diary index\n\n"
        f"- [[{tag} {day_str}]]\n\n"
        f"Back: [[{tag} Start here]]\n"
    )

    files[Path("Diary") / f"{tag} {day_str}.md"] = (
        f"# Diary {day_str} ({day_name})\n\n"
        f"- {now.strftime('%H:%M')} Initialized `{project_name}` (`{tag}`) via `ecosystem-init` ([.ecosystem.json]({manifest_uri})).\n\n"
        f"Back: [[{tag} diary index]] · [[{tag} Start here]]\n"
    )

    files[Path("Lessons") / f"{tag} lessons index.md"] = (
        f"# {tag} lessons index\n\n"
        f"Add `<TAG> lesson - <rule>.md` notes here as issues are discovered and prevented.\n\n"
        f"Back: [[{tag} Start here]]\n"
    )

    files[Path("Guides") / f"{tag} guides index.md"] = (
        f"# {tag} guides index\n\n"
        f"Add operational guides, runbooks, and instruction manuals using [[{tag} template - guide]].\n\n"
        f"Back: [[{tag} Start here]]\n"
    )

    files[Path("Decisions") / f"{tag} decisions {ym_str}.md"] = (
        f"# {tag} Decisions — {ym_str}\n\n"
        f"| Date | Decision (owner's words) | What it changed | Source |\n"
        f"|---|---|---|---|\n"
        f"| {hm_str} | Initialized project `{project_name}` (`{tag}`, `{handoff_mode}`) | Created `.ecosystem.json` and Obsidian folder | `ecosystem-init` |\n\n"
        f"Back: [[Record - {project_name}]]\n"
    )

    files[Path(f"{tag} Files map.md")] = (
        f"# {tag} Files map\n\n"
        f"Real project files live outside the vault (linked here, never copied):\n\n"
        f"- [Repository root ({repo_dir.name})]({repo_uri})\n"
        f"- [.ecosystem.json]({manifest_uri}) — project ecosystem configuration\n\n"
        f"Back: [[{tag} Start here]]\n"
    )

    files[Path(f"{tag} Tools and access.md")] = (
        f"# {tag} Tools and access\n\n"
        f"Account and tool names only (zero secrets, keys, or tokens).\n\n"
        f"- **Handoff mode:** `{handoff_mode}`\n"
        f"- **Hub repo (GitHub/HF):** `{hub_repo or 'unset'}`\n"
        f"- **Drive handoff folder:** `{drive_handoff_folder}`\n"
        f"- **GCS bucket:** `{handoff_bucket or 'unset'}`\n"
        f"- **GCP project:** `{gcp_project_id or 'unset'}`\n"
        f"- **Notebook ID:** `{notebook_id or 'unset'}`\n"
        f"- **Hygiene scheduler:** `{hygiene_scheduler}`\n\n"
        f"Back: [[{tag} Start here]]\n"
    )

    files[Path("Templates") / f"{tag} template - work item.md"] = (
        f"# <kind>: <name>\n\n"
        f"- Date / who asked / why (owner's words)\n"
        f"- What was done (steps, links to files)\n"
        f"- Result (numbers + source)\n"
        f"- Verdict: done / failed / partial, and what's next\n"
        f"- Lessons from it (links)\n\n"
        f"Back: [[Record - {project_name}]]\n"
    )

    files[Path("Templates") / f"{tag} template - guide.md"] = (
        f"# {tag} guide - <title>\n\n"
        f"One-sentence summary of what this guide helps the operator do and when to use it.\n\n"
        f"## Prerequisites\n"
        f"- Required accounts, tools, or permissions (names only, zero secrets)\n\n"
        f"## Steps\n"
        f"1. Step one (exact command or UI path)\n"
        f"2. Step two\n\n"
        f"## Verification\n"
        f"- How to confirm the procedure worked cleanly\n\n"
        f"## Troubleshooting\n"
        f"- Common failures and links to `[[{tag} lessons index]]`\n\n"
        f"Back: [[{tag} guides index]] · [[{tag} Start here]]\n"
    )

    return files


def init_project(
    *,
    repo_dir: str | Path,
    project_name: str,
    tag: str | None = None,
    vault_root: str | Path | None = None,
    vault_project_folder: str | None = None,
    no_obsidian: bool = False,
    handoff_dir: str | Path | None = None,
    handoff_mode: str = "1B",
    handoff_bucket: str | None = None,
    hub_repo: str | None = None,
    drive_handoff_folder: str = "AGY-Handoff",
    gcp_project_id: str | None = None,
    notebook_id: str | None = None,
    hygiene_scheduler: str = "none",
    force: bool = False,
    now: datetime | None = None,
    registry_path: str | Path | None = None,
) -> InitResult:
    """Initialize .ecosystem.json in repo_dir and scaffold Obsidian or plain `.handoff/`."""
    resolved_repo = Path(repo_dir).expanduser().resolve()
    manifest_path = resolved_repo / ".ecosystem.json"

    if no_obsidian:
        if vault_root is not None or vault_project_folder is not None:
            raise EcosystemConfigError(
                "Cannot combine no_obsidian=True with vault_root or vault_project_folder."
            )
        try:
            chosen_tag = tag if (isinstance(tag, str) and tag.strip()) else derive_project_tag(project_name)
        except RegistryError as exc:
            raise EcosystemConfigError(str(exc)) from exc
        clean_project, clean_tag, clean_hub_repo = _validate_inputs(
            project_name, chosen_tag, handoff_mode, hygiene_scheduler, hub_repo=hub_repo
        )
        try:
            resolved_handoff = _resolve_plain_handoff_dir(resolved_repo, handoff_dir)
        except RegistryError as exc:
            raise EcosystemConfigError(str(exc)) from exc
        if manifest_path.exists() and not force:
            raise EcosystemConfigError(
                f"{manifest_path} already exists; pass force=True (--force) to overwrite."
            )
        handoff_old_dir = resolved_handoff / "old"
        resolved_repo.mkdir(parents=True, exist_ok=True)
        handoff_old_dir.mkdir(parents=True, exist_ok=True)

        manifest: dict[str, Any] = {
            "schema_version": 1,
            "project_name": clean_project,
            "tag": clean_tag,
            "obsidian_enabled": False,
            "vault_root": None,
            "vault_project_folder": None,
            "handoff_dir": str(resolved_handoff),
            "handoff_mode": handoff_mode,
            "handoff_bucket": handoff_bucket,
            "drive_handoff_folder": drive_handoff_folder,
            "gcp_project_id": gcp_project_id,
            "notebook_id": notebook_id,
            "hygiene_scheduler": hygiene_scheduler,
        }
        if clean_hub_repo:
            manifest["hub_repo"] = clean_hub_repo
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        reg_path = upsert_project_entry(
            project_name=clean_project,
            tag=clean_tag,
            repo_dir=resolved_repo,
            vault_root=None,
            vault_project_dir=None,
            obsidian_enabled=False,
            handoff_dir=resolved_handoff,
            handoff_mode=handoff_mode if clean_hub_repo or handoff_mode != "1B" else None,
            hub_repo=clean_hub_repo,
            notebook_id=notebook_id,
            registry_path=registry_path,
        )
        return InitResult(
            manifest_path=manifest_path,
            vault_project_dir=None,
            handoff_old_dir=handoff_old_dir,
            created_files=(manifest_path,),
            registry_path=reg_path,
            handoff_dir=resolved_handoff,
            obsidian_enabled=False,
        )

    if handoff_dir is not None:
        raise EcosystemConfigError("handoff_dir is only supported when no_obsidian=True.")
    if not tag or vault_root is None:
        raise EcosystemConfigError("tag and vault_root are required unless no_obsidian=True.")

    clean_project, clean_tag, clean_hub_repo = _validate_inputs(
        project_name, tag, handoff_mode, hygiene_scheduler, hub_repo=hub_repo
    )
    try:
        resolved_vault, vault_project_dir = _resolve_vault_project_folder(
            vault_root,
            vault_project_folder,
            default_name=clean_project,
            require_exists=False,
        )
    except RegistryError as exc:
        raise EcosystemConfigError(str(exc)) from exc
    folder_name = vault_project_dir.name

    handoff_old_dir = resolved_vault / "_Handoff" / "old"

    if manifest_path.exists() and not force:
        raise EcosystemConfigError(
            f"{manifest_path} already exists; pass force=True (--force) to overwrite."
        )
    if vault_project_dir.exists() and any(vault_project_dir.iterdir()) and not force:
        raise EcosystemConfigError(
            f"{vault_project_dir} already exists and is non-empty; pass force=True to update."
        )

    current_time = now or _default_now()
    note_map = _build_note_contents(
        project_name=clean_project,
        tag=clean_tag,
        repo_dir=resolved_repo,
        manifest_path=manifest_path,
        handoff_mode=handoff_mode,
        handoff_bucket=handoff_bucket,
        hub_repo=clean_hub_repo,
        drive_handoff_folder=drive_handoff_folder,
        gcp_project_id=gcp_project_id,
        notebook_id=notebook_id,
        hygiene_scheduler=hygiene_scheduler,
        now=current_time,
    )

    # Check vault-wide unique note names BEFORE creating any files.
    existing_stems = _scan_existing_note_stems(resolved_vault)
    collisions: list[str] = []
    for rel_path in note_map:
        stem_key = rel_path.stem.casefold()
        if stem_key in existing_stems:
            existing_path = existing_stems[stem_key]
            target_abs = (vault_project_dir / rel_path).resolve()
            if existing_path.resolve() != target_abs:
                collisions.append(f"{rel_path.name} conflicts with {existing_path}")
    if collisions:
        raise CollisionError(
            "Unique note name collision(s) detected before writing: "
            + "; ".join(collisions)
        )

    # All preflight checks passed: perform writes.
    resolved_repo.mkdir(parents=True, exist_ok=True)
    for sub in ("Work", "Diary", "Lessons", "Guides", "Decisions", "Templates", "old"):
        (vault_project_dir / sub).mkdir(parents=True, exist_ok=True)
    handoff_old_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "schema_version": 1,
        "project_name": clean_project,
        "tag": clean_tag,
        "vault_root": str(resolved_vault),
        "vault_project_folder": folder_name,
        "handoff_mode": handoff_mode,
        "handoff_bucket": handoff_bucket,
        "drive_handoff_folder": drive_handoff_folder,
        "gcp_project_id": gcp_project_id,
        "notebook_id": notebook_id,
        "hygiene_scheduler": hygiene_scheduler,
    }
    if clean_hub_repo:
        manifest["hub_repo"] = clean_hub_repo
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    created: list[Path] = [manifest_path]
    for rel_path, content in note_map.items():
        abs_path = vault_project_dir / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(content, encoding="utf-8")
        created.append(abs_path)

    reg_path = upsert_project_entry(
        project_name=clean_project,
        tag=clean_tag,
        repo_dir=resolved_repo,
        vault_root=resolved_vault,
        vault_project_dir=vault_project_dir,
        obsidian_enabled=True,
        handoff_mode=handoff_mode if clean_hub_repo or handoff_mode != "1B" else None,
        hub_repo=clean_hub_repo,
        notebook_id=notebook_id,
        registry_path=registry_path,
    )

    return InitResult(
        manifest_path=manifest_path,
        vault_project_dir=vault_project_dir,
        handoff_old_dir=handoff_old_dir,
        created_files=tuple(created),
        registry_path=reg_path,
        handoff_dir=resolved_vault / "_Handoff",
        obsidian_enabled=True,
    )


def _validate_inbox_plan_content(text: str, filename: str) -> None:
    """Enforce size, secret-free, and model-word-free rules before writing to `_Handoff/`."""
    size = len(text.encode("utf-8"))
    if size > MAX_INBOX_BYTES:
        raise EcosystemConfigError(
            f"Inbox plan {filename} exceeds maximum size of {MAX_INBOX_BYTES} bytes (got {size} bytes)."
        )
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise EcosystemConfigError(
                f"Inbox plan {filename} contains a possible secret ({label}); remove credentials before importing."
            )
    prose = LINK_TARGET_RE.sub("](LINK)", text)
    match = MODEL_RE.search(prose)
    if match:
        raise EcosystemConfigError(
            f"Inbox plan {filename} contains disallowed AI vendor/model word '{match.group(0)}' in prose."
        )


def parse_inbox_plan_file(inbox_path: str | Path) -> dict[str, str]:
    """Read a plain-name `_Inbox` Markdown file and extract metadata."""
    path = Path(inbox_path).expanduser().resolve()
    if not path.is_file():
        raise EcosystemConfigError(f"Inbox plan file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise EcosystemConfigError(f"Inbox plan file is empty: {path}")
    _validate_inbox_plan_content(text, path.name)

    fields: dict[str, str] = {}
    fm_match = FRONTMATTER_RE.match(text)
    if fm_match:
        for line in FRONTMATTER_LINE_SPLIT_RE.split(fm_match.group(1)):
            kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
            if not kv:
                continue
            val = kv.group(2).strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
                val = val[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            fields[kv.group(1).strip()] = val

    project = LINE_SEP_RE.sub(" ", fields.get("project", "")).strip()
    title = LINE_SEP_RE.sub(" ", fields.get("title", "")).strip()
    if not title:
        stem = path.stem
        if "__" in stem:
            proj_part, title_part = stem.split("__", 1)
            if not project:
                project = proj_part.replace("-", " ").title()
            title = title_part.replace("-", " ")
        else:
            title = stem
    if not project:
        raise EcosystemConfigError(
            f"Inbox plan {path.name} is missing a 'project' frontmatter field; pass --project explicitly."
        )
    return {"project": project, "title": title, "content": text}


def _safe_archive_path(old_dir: Path, filename: str, now: datetime) -> Path:
    candidate = old_dir / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    ext = Path(filename).suffix
    stamp = now.strftime("%Y%m%d-%H%M%S")
    numbered = old_dir / f"{stem} ({stamp}){ext}"
    counter = 1
    while numbered.exists():
        numbered = old_dir / f"{stem} ({stamp}-{counter}){ext}"
        counter += 1
    return numbered


def init_from_inbox(
    inbox_file: str | Path,
    *,
    repo_dir: str | Path,
    tag: str | None = None,
    vault_root: str | Path | None = None,
    project_name: str | None = None,
    vault_project_folder: str | None = None,
    no_obsidian: bool = False,
    handoff_dir: str | Path | None = None,
    handoff_mode: str = "1B",
    handoff_bucket: str | None = None,
    hub_repo: str | None = None,
    drive_handoff_folder: str = "AGY-Handoff",
    gcp_project_id: str | None = None,
    notebook_id: str | None = None,
    hygiene_scheduler: str = "none",
    force: bool = False,
    now: datetime | None = None,
    registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Bootstrap a brand-new project from an unmatched `_Inbox` plan cleanly."""
    parsed = parse_inbox_plan_file(inbox_file)
    chosen_project = (project_name or parsed["project"]).strip()
    try:
        title_slug = slugify_project(parsed["title"])
    except RegistryError as exc:
        raise EcosystemConfigError(str(exc)) from exc

    current_time = now or _default_now()

    if no_obsidian:
        if vault_root is not None or vault_project_folder is not None:
            raise EcosystemConfigError(
                "Cannot combine no_obsidian=True with vault_root or vault_project_folder."
            )
        try:
            chosen_tag = tag if (isinstance(tag, str) and tag.strip()) else derive_project_tag(chosen_project)
        except RegistryError as exc:
            raise EcosystemConfigError(str(exc)) from exc
        clean_project, clean_tag, _clean_hub_repo = _validate_inputs(
            chosen_project, chosen_tag, handoff_mode, hygiene_scheduler, hub_repo=hub_repo
        )
        promoted_name = f"{clean_tag} plan - {title_slug}.md"
        init_res = init_project(
            repo_dir=repo_dir,
            project_name=clean_project,
            tag=clean_tag,
            no_obsidian=True,
            handoff_dir=handoff_dir,
            handoff_mode=handoff_mode,
            handoff_bucket=handoff_bucket,
            hub_repo=hub_repo,
            drive_handoff_folder=drive_handoff_folder,
            gcp_project_id=gcp_project_id,
            notebook_id=notebook_id,
            hygiene_scheduler=hygiene_scheduler,
            force=force,
            now=current_time,
            registry_path=registry_path,
        )
        dest_handoff_dir = init_res.handoff_dir
        assert dest_handoff_dir is not None
        target_path = (dest_handoff_dir / promoted_name).resolve()
    else:
        if not tag or vault_root is None:
            raise EcosystemConfigError("tag and vault_root are required unless no_obsidian=True.")
        clean_project, clean_tag, _clean_hub_repo = _validate_inputs(
            chosen_project, tag, handoff_mode, hygiene_scheduler, hub_repo=hub_repo
        )
        promoted_name = f"{clean_tag} plan - {title_slug}.md"
        resolved_vault = Path(vault_root).expanduser().resolve()
        dest_handoff_dir = resolved_vault / "_Handoff"
        target_path = (dest_handoff_dir / promoted_name).resolve()

        # Preflight collision check for the promoted plan name before writing anything.
        existing_stems = _scan_existing_note_stems(resolved_vault)
        promoted_stem = Path(promoted_name).stem.casefold()
        if promoted_stem in existing_stems and existing_stems[promoted_stem].resolve() != target_path:
            raise CollisionError(
                f"Promoted plan {promoted_name} conflicts with existing note {existing_stems[promoted_stem]}"
            )

        init_res = init_project(
            repo_dir=repo_dir,
            project_name=clean_project,
            tag=clean_tag,
            vault_root=resolved_vault,
            vault_project_folder=vault_project_folder,
            handoff_mode=handoff_mode,
            handoff_bucket=handoff_bucket,
            hub_repo=hub_repo,
            drive_handoff_folder=drive_handoff_folder,
            gcp_project_id=gcp_project_id,
            notebook_id=notebook_id,
            hygiene_scheduler=hygiene_scheduler,
            force=force,
            now=current_time,
            registry_path=registry_path,
        )

    dest_handoff_dir.mkdir(parents=True, exist_ok=True)
    archived_previous: str | None = None
    if target_path.exists() and target_path.read_text(encoding="utf-8") != parsed["content"]:
        archive_dest = _safe_archive_path(init_res.handoff_old_dir, promoted_name, current_time)
        target_path.replace(archive_dest)
        archived_previous = f"old/{archive_dest.name}"

    if not target_path.exists() or target_path.read_text(encoding="utf-8") != parsed["content"]:
        target_path.write_text(parsed["content"], encoding="utf-8")

    return {
        "init": init_res.to_dict(),
        "promoted_plan": str(target_path),
        "archived_previous": archived_previous,
    }
