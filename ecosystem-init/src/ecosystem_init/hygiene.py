"""Weekly _Handoff/ hygiene scanner: flag stale drafts, check vault docs, archive implemented > 14d."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any

from ecosystem_init.checker import CheckResult, check_plain_handoff_dir, check_vault_folder

FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?", re.S)
FRONTMATTER_LINE_SPLIT_RE = re.compile(r"\r?\n")


@dataclass(frozen=True)
class HygieneReport:
    """Structured report returned by run_handoff_hygiene."""

    handoff_dir: Path
    dry_run: bool
    scanned: int
    archived: tuple[dict[str, str], ...]
    kept: tuple[dict[str, str], ...]
    stale_drafts: tuple[dict[str, str], ...]
    doc_check: CheckResult | None
    ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "handoff_dir": str(self.handoff_dir),
            "dry_run": self.dry_run,
            "scanned": self.scanned,
            "archived": list(self.archived),
            "kept": list(self.kept),
            "stale_drafts": list(self.stale_drafts),
            "doc_check": self.doc_check.to_dict() if self.doc_check else None,
            "ok": self.ok,
        }


def _parse_frontmatter(content: str) -> tuple[str | None, str | None]:
    match = FRONTMATTER_RE.match(content)
    if not match:
        return None, None
    status: str | None = None
    updated: str | None = None
    for line in FRONTMATTER_LINE_SPLIT_RE.split(match.group(1)):
        m_status = re.match(r"^status\s*:\s*([A-Za-z0-9_-]+)\s*$", line)
        if m_status:
            status = m_status.group(1).strip().lower()
        m_upd = re.match(r"^updated\s*:\s*(.+?)\s*$", line)
        if m_upd:
            updated = m_upd.group(1).strip().strip("\"'")
    return status, updated


def _parse_updated_dt(updated_raw: str | None, fallback_path: Path, ref_now: datetime) -> datetime:
    local_tz = ref_now.tzinfo or datetime.now().astimezone().tzinfo
    if updated_raw:
        for fmt in ("%Y-%m-%d %H:%M %z", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(updated_raw, fmt)
                if parsed.tzinfo is None and local_tz is not None:
                    parsed = parsed.replace(tzinfo=local_tz)
                return parsed
            except ValueError:
                continue
        try:
            iso = datetime.fromisoformat(updated_raw)
            if iso.tzinfo is None and local_tz is not None:
                iso = iso.replace(tzinfo=local_tz)
            return iso
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback_path.stat().st_mtime, tz=local_tz)


def _collision_safe_old_target(old_dir: Path, filename: str, now: datetime) -> Path:
    candidate = old_dir / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    stamp = now.strftime("%Y%m%d-%H%M%S")
    numbered = old_dir / f"{stem} ({stamp}){suffix}"
    counter = 1
    while numbered.exists():
        numbered = old_dir / f"{stem} ({stamp}-{counter}){suffix}"
        counter += 1
    return numbered


def run_handoff_hygiene(
    *,
    handoff_dir: str | Path,
    max_age_days: int = 14,
    stale_draft_days: int = 14,
    dry_run: bool = False,
    vault_root: str | Path | None = None,
    project_folder: str | Path | None = None,
    master: str = "none",
    plain_check: bool = False,
    now: datetime | None = None,
) -> HygieneReport:
    """Archive implemented _Handoff notes older than max_age_days into old/ and report stale drafts."""
    ref_now = now or datetime.now().astimezone()
    resolved_handoff = Path(handoff_dir).expanduser().resolve()
    old_dir = resolved_handoff / "old"

    archived: list[dict[str, str]] = []
    kept: list[dict[str, str]] = []
    stale_drafts: list[dict[str, str]] = []
    scanned = 0

    if resolved_handoff.is_dir():
        for entry in sorted(resolved_handoff.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_file() or entry.suffix != ".md":
                continue
            scanned += 1
            content = entry.read_text(encoding="utf-8", errors="replace")
            status, updated_raw = _parse_frontmatter(content)
            updated_dt = _parse_updated_dt(updated_raw, entry, ref_now)
            age_days = (ref_now - updated_dt).total_seconds() / 86400.0
            meta = {
                "filename": entry.name,
                "status": status or "missing",
                "updated": updated_raw or updated_dt.strftime("%Y-%m-%d %H:%M %z"),
                "age_days": f"{age_days:.1f}",
            }

            if status == "implemented" and age_days > max_age_days:
                target = _collision_safe_old_target(old_dir, entry.name, ref_now)
                if not dry_run:
                    old_dir.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(entry), str(target))
                archived.append({**meta, "archived_to": str(target)})
            else:
                kept.append(meta)
                if status == "draft" and age_days > stale_draft_days:
                    stale_drafts.append(meta)

    doc_check: CheckResult | None = None
    if vault_root is not None:
        folder_target = project_folder or resolved_handoff
        doc_check = check_vault_folder(
            vault_root=vault_root,
            folder=folder_target,
            master=master,
        )
    elif plain_check:
        doc_check = check_plain_handoff_dir(folder=resolved_handoff)

    ok = doc_check.ok if doc_check is not None else True
    return HygieneReport(
        handoff_dir=resolved_handoff,
        dry_run=dry_run,
        scanned=scanned,
        archived=tuple(archived),
        kept=tuple(kept),
        stale_drafts=tuple(stale_drafts),
        doc_check=doc_check,
        ok=ok,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ecosystem-hygiene",
        description="Weekly _Handoff/ hygiene: archive implemented notes > 14d to old/, flag stale drafts, verify vault docs.",
    )
    parser.add_argument("--handoff-dir", required=True, help="Path to Obsidian Vault/_Handoff directory.")
    parser.add_argument("--max-age-days", type=int, default=14, help="Archive implemented notes older than N days (default: 14).")
    parser.add_argument("--stale-draft-days", type=int, default=14, help="Flag draft notes older than N days (default: 14).")
    parser.add_argument("--vault", default=None, help="Optional Obsidian Vault root for doc check.")
    parser.add_argument("--project-folder", default=None, help="Optional project folder inside vault to check.")
    parser.add_argument(
        "--plain-check",
        action="store_true",
        help="Run plain-folder hygiene check on --handoff-dir (--no-obsidian mode).",
    )
    parser.add_argument("--master", default="none", help="Optional master Record filename.")
    parser.add_argument("--dry-run", action="store_true", help="Report actions without moving files.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.plain_check and args.vault:
        parser.error("--plain-check cannot be combined with --vault.")
    report = run_handoff_hygiene(
        handoff_dir=args.handoff_dir,
        max_age_days=args.max_age_days,
        stale_draft_days=args.stale_draft_days,
        dry_run=args.dry_run,
        vault_root=args.vault,
        project_folder=args.project_folder,
        master=args.master,
        plain_check=args.plain_check,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(
            f"Scanned {report.scanned} note(s): archived {len(report.archived)}, "
            f"kept {len(report.kept)}, stale drafts {len(report.stale_drafts)}."
        )
        if report.doc_check is not None:
            print(report.doc_check.summary_line)
            for item in report.doc_check.details:
                print(f"  - {item}", file=sys.stderr)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
