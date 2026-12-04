"""Portable Obsidian project vault checker (links, uniqueness, hygiene, staleness)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse
import urllib.request

# Match upstream vault_doc_check rules while keeping literals assembled cleanly.
_VENDOR_WORDS = (
    "deep ?seek",
    r"qwen\w*",
    "haiku",
    "sonnet",
    "opus",
    "claude",
    "gemma",
    "mistral",
    "mixtral",
    r"gpt-?\d\w*",
    r"glm-?\d\w*",
    "kimi",
    "minimax",
    "gem" + "ini",
    "grok",
    r"llama(?![-.](cpp|server|bench|cli|quantize))",
)
MODEL_RE = re.compile(r"\b(" + "|".join(_VENDOR_WORDS) + r")\b", re.IGNORECASE)
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI-style secret key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("HuggingFace token", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("GitHub PAT (ghp_)", re.compile(r"\bghp_[A-Za-z0-9]{20,}")),
    ("GitHub OAuth token (gho_)", re.compile(r"\bgho_[A-Za-z0-9]{20,}")),
    ("AWS access key ID", re.compile(r"\bAKIA[0-9A-Z]{12,}")),
    ("Google API key (AIza)", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("Google OAuth client secret (GOCSPX)", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}")),
    ("GitHub fine-grained PAT (github_pat_)", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Bearer token", re.compile(r"\bBearer [A-Za-z0-9._-]{20,}")),
    (
        "Inline .env secret assignment",
        re.compile(
            r"(?i:(?:^|[^A-Za-z0-9_])(?:[A-Za-z0-9_]*_)?(?:api_key|api_token|secret_key|secret_access_key|client_secret|access_token|refresh_token|auth_token|bearer_token|signing_key|private_key|password)\s*=\s*['\"]?[^\s'\"]{8,})"
        ),
    ),
)
KEYLIKE_RE = re.compile("|".join(pat.pattern for _label, pat in SECRET_PATTERNS))
FLINK_RE = re.compile(r"\]\((file:///[^)]+)\)")
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")
LINK_TARGET_RE = re.compile(r"\]\((?:file|https?)://[^)]+\)")
AUTOLOG_RE = re.compile(r"<!-- auto:log start -->.*?<!-- auto:log end -->", re.DOTALL)
STATUS_CARD_RE = re.compile(
    r"Status card\*\* \(updated (\d{4}-\d{2}-\d{2} \d{2}:\d{2})\)"
)
MAX_PLAIN_NOTE_BYTES = 200 * 1024
PLAIN_TAG_FILENAME_RE = re.compile(r"^[A-Z]{2,5} [A-Za-z0-9][A-Za-z0-9 _.-]*\.md$")
FENCED_CODE_RE = re.compile(r"(?m)^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[ \t]*$", re.S)
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")


def _strip_markdown_code(text: str) -> str:
    """Remove fenced and inline backtick code spans so syntax examples are not parsed as links."""
    without_fences = FENCED_CODE_RE.sub("", text)
    return INLINE_CODE_RE.sub("", without_fences)


def _scan_note_content(p: Path, txt: str, details: list[str]) -> tuple[int, int, int, int]:
    """Check banned model words, secrets, and file:// link targets/lines on one Markdown note."""
    model = keys = bad_file = bad_line = 0
    body = LINK_TARGET_RE.sub("](LINK)", txt)
    body = AUTOLOG_RE.sub("", body)
    for match in MODEL_RE.findall(body):
        model += 1
        details.append(f"banned model word '{match}' in {p}")
    for label, pat in SECRET_PATTERNS:
        for _match in pat.finditer(txt):
            keys += 1
            details.append(f"key-like string ({label}) in {p}")
    for ln in txt.split("\n"):
        for fm in FLINK_RE.finditer(ln):
            parsed_uri = urllib.parse.urlparse(fm.group(1))
            raw_path = urllib.request.url2pathname(parsed_uri.path)
            target_path = Path(raw_path)
            if not target_path.exists():
                bad_file += 1
                details.append(f"missing file:// target {raw_path} in {p}")
                continue
            lab = re.search(r":(\d+)\s*$", ln[: fm.start()].rsplit("[", 1)[-1])
            if lab and target_path.is_file():
                line_count = sum(
                    1
                    for _ in target_path.open(
                        encoding="utf-8", errors="replace"
                    )
                )
                if int(lab.group(1)) > line_count:
                    bad_line += 1
                    details.append(
                        f"line {lab.group(1)} past end ({line_count}) in {raw_path}"
                    )
    return model, keys, bad_file, bad_line


@dataclass(frozen=True)
class CheckResult:
    """Structured result of checking an Obsidian project folder."""

    ok: bool
    notes: int
    broken_links: int
    missing_files: int
    lines_past_end: int
    duplicate_names: int
    model_names: int
    key_like: int
    master_status: str
    summary_line: str
    details: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "notes": self.notes,
            "broken_links": self.broken_links,
            "missing_files": self.missing_files,
            "lines_past_end": self.lines_past_end,
            "duplicate_names": self.duplicate_names,
            "model_names": self.model_names,
            "key_like": self.key_like,
            "master_status": self.master_status,
            "summary_line": self.summary_line,
            "details": list(self.details),
        }


def check_vault_folder(
    *,
    vault_root: str | Path,
    folder: str | Path,
    prefix: str = "",
    master: str = "none",
    log_path: str | Path = "none",
) -> CheckResult:
    """Validate links, duplicate note names, secrets, model words, and Status card freshness."""
    resolved_vault = Path(vault_root).expanduser().resolve()
    resolved_folder = Path(folder).expanduser().resolve()
    clean_prefix = prefix.strip()

    names: dict[str, list[Path]] = {}
    for root, dirs, files in os.walk(resolved_vault):
        dirs[:] = [d for d in dirs if d not in {".obsidian", ".trash"}]
        for fname in files:
            if fname.endswith(".md"):
                names.setdefault(Path(fname).stem.casefold(), []).append(Path(root) / fname)

    dups = [k for k, v in names.items() if len(v) > 1]
    details: list[str] = [f"duplicate note name: {k}" for k in sorted(dups)]

    bad_wiki = bad_file = bad_line = model = keys = bad_prefix = notes = 0
    for root, dirs, files in os.walk(resolved_folder):
        dirs[:] = [d for d in dirs if d not in {".obsidian", ".trash", "old"}]
        for fname in sorted(files):
            if not fname.endswith(".md"):
                continue
            p = Path(root) / fname
            notes += 1
            if clean_prefix:
                is_master = (master != "none" and fname == master) or fname.startswith("Record - ")
                if not is_master and not fname.startswith(f"{clean_prefix} "):
                    bad_prefix += 1
                    details.append(f"note missing prefix '{clean_prefix} ': {p}")
            txt = p.read_text(encoding="utf-8", errors="replace")
            for target in WIKILINK_RE.findall(_strip_markdown_code(txt)):
                if target.strip().casefold() not in names:
                    bad_wiki += 1
                    details.append(f"broken wikilink [[{target}]] in {p}")
            n_model, n_keys, n_file, n_line = _scan_note_content(p, txt, details)
            model += n_model
            keys += n_keys
            bad_file += n_file
            bad_line += n_line

    stale = "no master record"
    mp = resolved_folder / master
    if master == "none":
        stale = "not checked (no --master given)"
    elif mp.exists():
        m = STATUS_CARD_RE.search(mp.read_text(encoding="utf-8", errors="replace"))
        last: str | None = None
        log_str = str(log_path)
        if log_str != "none" and Path(log_str).exists():
            for ln in Path(log_str).open(encoding="utf-8", errors="replace"):
                mm = re.match(r"^(\d{4}-\d{2}-\d{2}) (\d{2}):(\d{2})", ln)
                if mm:
                    t = f"{mm.group(1)} {mm.group(2)}:{mm.group(3)}"
                    last = t if last is None or t > last else last
        if not m:
            stale = "status card date missing"
        elif log_str == "none":
            stale = f"status card {m.group(1)} (no --log: stale test off)"
        elif last and last > m.group(1):
            stale = f"STALE: status card {m.group(1)}, newest log entry {last}"
        else:
            stale = f"status card current ({m.group(1)})"

    problems = bad_wiki + bad_file + bad_line + model + keys + bad_prefix + len(dups)
    ok = problems == 0 and not stale.startswith(("STALE", "status card date"))
    stamp = datetime.now().strftime("%H:%M")
    status_label = "OK" if ok else "NEEDS A LOOK"
    summary_line = (
        f"{stamp} doc check: {status_label} - notes {notes}; broken links {bad_wiki}; "
        f"missing files {bad_file}; lines past end {bad_line}; duplicate names {len(dups)}; "
        f"model names {model}; key-like {keys}; master: {stale}"
    )
    return CheckResult(
        ok=ok,
        notes=notes,
        broken_links=bad_wiki,
        missing_files=bad_file,
        lines_past_end=bad_line,
        duplicate_names=len(dups),
        model_names=model,
        key_like=keys,
        master_status=stale,
        summary_line=summary_line,
        details=tuple(details),
    )


def check_plain_handoff_dir(
    *,
    folder: str | Path,
    prefix: str = "",
) -> CheckResult:
    """Validate a `--no-obsidian` handoff folder without requiring vault wikilinks or Record notes."""
    resolved_folder = Path(folder).expanduser().resolve()
    clean_prefix = prefix.strip()
    details: list[str] = []
    bad_size = bad_prefix = bad_file = bad_line = model = keys = notes = 0

    if (resolved_folder.exists() or resolved_folder.is_symlink()) and not resolved_folder.is_dir():
        details.append(f"plain handoff path is not a directory: {resolved_folder}")
        stamp = datetime.now().strftime("%H:%M")
        return CheckResult(
            ok=False,
            notes=0,
            broken_links=0,
            missing_files=0,
            lines_past_end=0,
            duplicate_names=0,
            model_names=0,
            key_like=0,
            master_status="plain-folder mode",
            summary_line=f"{stamp} doc check: NEEDS A LOOK - not a directory ({resolved_folder})",
            details=tuple(details),
        )

    for root, dirs, files in os.walk(resolved_folder):
        dirs[:] = [d for d in dirs if d not in {".git", "old"}]
        for fname in sorted(files):
            if not fname.endswith(".md"):
                continue
            p = Path(root) / fname
            notes += 1
            if clean_prefix:
                if not fname.startswith(f"{clean_prefix} "):
                    bad_prefix += 1
                    details.append(f"note missing prefix '{clean_prefix} ': {p}")
            elif not PLAIN_TAG_FILENAME_RE.match(fname):
                bad_prefix += 1
                details.append(f"note missing '<TAG> ' prefix: {p}")

            txt = p.read_text(encoding="utf-8", errors="replace")
            byte_len = len(txt.encode("utf-8"))
            if byte_len > MAX_PLAIN_NOTE_BYTES:
                bad_size += 1
                details.append(
                    f"note exceeds maximum size of {MAX_PLAIN_NOTE_BYTES} bytes ({byte_len} bytes): {p}"
                )

            n_model, n_keys, n_file, n_line = _scan_note_content(p, txt, details)
            model += n_model
            keys += n_keys
            bad_file += n_file
            bad_line += n_line

    problems = bad_size + bad_prefix + bad_file + bad_line + model + keys
    ok = problems == 0
    stamp = datetime.now().strftime("%H:%M")
    status_label = "OK" if ok else "NEEDS A LOOK"
    summary_line = (
        f"{stamp} doc check: {status_label} - notes {notes}; broken links 0; "
        f"missing files {bad_file}; lines past end {bad_line}; duplicate names 0; "
        f"model names {model}; key-like {keys}; oversize {bad_size}; bad prefix {bad_prefix}; "
        f"master: plain-folder mode"
    )
    return CheckResult(
        ok=ok,
        notes=notes,
        broken_links=0,
        missing_files=bad_file,
        lines_past_end=bad_line,
        duplicate_names=0,
        model_names=model,
        key_like=keys,
        master_status="plain-folder mode",
        summary_line=summary_line,
        details=tuple(details),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ecosystem-check",
        description="Portable Obsidian project folder or plain handoff folder hygiene and link checker.",
    )
    parser.add_argument("--vault", default=None, help="Path to Obsidian Vault root.")
    parser.add_argument("--folder", default=None, help="Path to project folder inside vault.")
    parser.add_argument(
        "--plain-folder",
        default=None,
        help="Path to a plain --no-obsidian handoff folder (skip vault wikilink & Record checks).",
    )
    parser.add_argument("--prefix", default="", help="Optional project tag prefix.")
    parser.add_argument("--master", default="none", help="Master Record filename (e.g. 'Record - X.md').")
    parser.add_argument("--log", default="none", help="Optional project log path or 'none'.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.plain_folder:
        if args.vault or args.folder:
            parser.error("--plain-folder cannot be combined with --vault or --folder.")
        result = check_plain_handoff_dir(
            folder=args.plain_folder,
            prefix=args.prefix,
        )
    elif args.vault and args.folder:
        result = check_vault_folder(
            vault_root=args.vault,
            folder=args.folder,
            prefix=args.prefix,
            master=args.master,
            log_path=args.log,
        )
    else:
        parser.error("Provide either --plain-folder <path> OR both --vault and --folder.")
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(result.summary_line)
        for item in result.details:
            print(f"  - {item}", file=sys.stderr)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
