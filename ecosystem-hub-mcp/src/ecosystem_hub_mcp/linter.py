"""Write-time linter and frontmatter normalizer for Obsidian _Handoff notes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_BYTES = 200 * 1024
MAX_SNAPSHOT_BYTES = 16 * 1024
MAX_RUN_CARD_BYTES = 16 * 1024
STALE_SNAPSHOT_HOURS = 168.0
OFFSET_TZ_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")

TAG_FILENAME_RE = re.compile(r"^[A-Z]{2,5} [A-Za-z0-9][A-Za-z0-9 _.-]*\.md$")
TAG_PREFIX_RE = re.compile(r"^[A-Z]{2,5}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
DATETIME_SUFFIX_RE = re.compile(r"-\d{8}-\d{4}(?:-\d{2})?$")
INBOX_FILENAME_RE = re.compile(r"^([a-z0-9][a-z0-9-]{0,63})__([a-z0-9][a-z0-9-]{0,63})\.md$")
RUN_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.json$")

MODEL_RE = re.compile(
    r"\b(deep ?seek|qwen\w*|haiku|sonnet|opus|claude|gemma|mistral|mixtral|"
    r"gpt-?\d\w*|glm-?\d\w*|kimi|minimax|gemini|grok|"
    r"llama(?![-.](cpp|server|bench|cli|quantize)))\b",
    re.I,
)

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

FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?", re.S)
FRONTMATTER_LINE_SPLIT_RE = re.compile(r"\r?\n")
LINE_SEP_RE = re.compile(r"[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
MARKDOWN_LINK_TARGET_RE = re.compile(r"\]\((?:file|https?)://[^)]+\)")

NoteStatus = Literal["draft", "approved", "implemented"]
ALLOWED_STATUSES = {"draft", "approved", "implemented"}

VALID_HANDLERS = frozenset({"antigravity", "bcb", "manual"})
VALID_RUNNERS = frozenset({"local", "cloud"})
BOT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
NON_EXECUTABLE_INBOX_STATUSES = frozenset(
    {
        "draft",
        "claimed",
        "processing",
        "completed",
        "failed",
        "quarantined",
        "stuck",
        "implemented",
    }
)
LOOP_GUARD_FIELDS = (
    "bot_execution_id",
    "claim_execution_id",
    "x_bot_execution_id",
    "x-bot-execution-id",
)
INBOX_HUB_BASENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]*\.md$")
UNICODE_LINE_SEP_RE = re.compile(r"[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
ROUTING_CHECK_FIELDS = (
    "project_slug",
    "status",
    "handler",
    "target_bot",
    "runner",
    "executor_preference",
    "task_id",
)


class LintError(ValueError):
    """Raised when a handoff note violates vault naming, safety, or size rules."""


def validate_filename(filename: str) -> str:
    """Validate that a handoff note filename uses `<TAG> <name>.md` with no traversal."""
    if not isinstance(filename, str) or not filename:
        raise LintError("Filename must be a non-empty string.")
    if "\x00" in filename or "/" in filename or "\\" in filename or ".." in filename:
        raise LintError("Filename must be a single basename inside _Handoff/ without path separators or '..'.")
    if not TAG_FILENAME_RE.match(filename):
        raise LintError(
            "Filename must start with a 2-5 uppercase letter <TAG> followed by a space and end with '.md' "
            "(for example: 'EC plan - smoke test.md')."
        )
    return filename


def validate_tag(tag: str | None) -> str | None:
    """Validate an optional tag filter."""
    if tag is None:
        return None
    cleaned = tag.strip()
    if not cleaned:
        return None
    if not TAG_PREFIX_RE.match(cleaned):
        raise LintError("Tag filter must be 2-5 uppercase ASCII letters (for example: 'GE' or 'EC').")
    return cleaned


def validate_content(content: str) -> None:
    """Enforce size, secret-free, and model-name-free rules on note content."""
    if not isinstance(content, str) or not content.strip():
        raise LintError("Note content must be non-empty Markdown text.")

    size = len(content.encode("utf-8"))
    if size > MAX_BYTES:
        raise LintError(f"Note content exceeds maximum size of {MAX_BYTES} bytes (got {size} bytes).")

    _check_no_secrets_or_models(content, "note")


def _check_no_secrets_or_models(text: str, field_name: str = "content") -> None:
    """Validate arbitrary prose text against secret patterns and banned model words."""
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise LintError(
                f"Rejected {field_name}: detected possible secret ({label}). Remove credentials before saving."
            )
    # Match vault_doc_check.py behavior: URLs/file paths inside markdown link targets are not prose.
    prose = MARKDOWN_LINK_TARGET_RE.sub("](LINK)", text)
    match = MODEL_RE.search(prose)
    if match:
        raise LintError(
            f"Rejected {field_name}: AI vendor/model name '{match.group(0)}' is not allowed in vault prose. "
            "Use role names instead (such as 'the planner', 'the builder', or 'the checker')."
        )


def slugify_segment(value: str, field_name: str = "value") -> str:
    """Convert a project name or title to a safe lowercase hyphenated slug."""
    if not isinstance(value, str) or not value.strip():
        raise LintError(f"{field_name.capitalize()} must be a non-empty string.")
    if "\x00" in value or "/" in value or "\\" in value or ".." in value:
        raise LintError(f"{field_name.capitalize()} must not contain path separators or '..'.")
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    if not slug or slug == "old" or not SLUG_RE.match(slug):
        raise LintError(
            f"{field_name.capitalize()} must produce a valid slug matching ^[a-z0-9][a-z0-9-]{{0,63}}$ (and not 'old')."
        )
    return slug


def append_datetime_suffix(title_slug: str, now: datetime | None = None, tz_spec: str | None = None) -> str:
    """Ensure a handoff title slug ends with `-YYYYMMDD-HHMM`, staying within 64 chars."""
    if not isinstance(title_slug, str) or not title_slug.strip():
        raise LintError("Title must be a non-empty string.")
    if "\x00" in title_slug or "/" in title_slug or "\\" in title_slug or ".." in title_slug:
        raise LintError("Title must not contain path separators or '..'.")
    base = re.sub(r"[^a-z0-9]+", "-", title_slug.strip().lower()).strip("-")
    if not base or base == "old":
        raise LintError("Title must produce a valid slug (and not 'old').")
    if DATETIME_SUFFIX_RE.search(base) and SLUG_RE.match(base):
        return base
    tz = resolve_timezone(tz_spec)
    current = now.astimezone(tz) if now else datetime.now(tz)
    stamp = current.strftime("%Y%m%d-%H%M")
    max_base = 64 - 1 - len(stamp)
    trimmed = base[:max_base].rstrip("-")
    return f"{trimmed}-{stamp}" if trimmed else f"plan-{stamp}"


def make_inbox_filename(project: str, title: str) -> tuple[str, str, str]:
    """Return `(project_slug, title_slug, '<project-slug>__<title-slug>.md')`."""
    clean_title = title[:-3] if isinstance(title, str) and title.lower().endswith(".md") else title
    project_slug = slugify_segment(project, "project")
    title_slug = slugify_segment(clean_title, "title")
    return project_slug, title_slug, f"{project_slug}__{title_slug}.md"


def validate_inbox_filename(filename: str) -> tuple[str, str]:
    """Validate an `_Inbox/` note filename (`<project-slug>__<title-slug>.md`)."""
    if not isinstance(filename, str) or not filename:
        raise LintError("Inbox filename must be a non-empty string.")
    if "\x00" in filename or "/" in filename or "\\" in filename or ".." in filename:
        raise LintError("Inbox filename must be a basename without path separators or '..'.")
    match = INBOX_FILENAME_RE.match(filename)
    if not match or match.group(1) == "old" or match.group(2) == "old":
        raise LintError("Inbox filename must match '<project-slug>__<title-slug>.md'.")
    return match.group(1), match.group(2)


def validate_run_filename(filename: str) -> str:
    """Validate an `_Runs/<project-slug>/` JSON card filename."""
    if not isinstance(filename, str) or not filename:
        raise LintError("Run filename must be a non-empty string.")
    if "\x00" in filename or "/" in filename or "\\" in filename or ".." in filename:
        raise LintError("Run filename must be a basename without path separators or '..'.")
    if not RUN_FILENAME_RE.match(filename):
        raise LintError("Run filename must be an ASCII alphanumeric basename ending with '.json'.")
    return filename


def validate_snapshot_content(content: str) -> None:
    """Validate a 1-page Project Snapshot (`<= 16,384` bytes, secret-free, model-word-free)."""
    validate_content(content)
    size = len(content.encode("utf-8"))
    if size > MAX_SNAPSHOT_BYTES:
        raise LintError(
            f"Snapshot content exceeds maximum size of {MAX_SNAPSHOT_BYTES} bytes (got {size} bytes)."
        )


def validate_run_card(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a Colab Run Card payload (`<= 16,384` bytes)."""
    if not isinstance(payload, dict):
        raise LintError("Run card payload must be a JSON object.")

    raw_project = payload.get("project", "")
    project_slug = slugify_segment(raw_project, "project")
    clean_project = _strip_line_breaks(raw_project)
    _check_no_secrets_or_models(clean_project, "project")

    raw_run_id = payload.get("run_id", "")
    run_id = slugify_segment(raw_run_id, "run_id")

    raw_metrics = payload.get("metrics")
    if not isinstance(raw_metrics, dict) or not raw_metrics:
        raise LintError("Run card 'metrics' must be a non-empty mapping of metric names to finite numbers.")
    metrics: dict[str, float | int] = {}
    for k, v in raw_metrics.items():
        if not isinstance(k, str) or not k.strip():
            raise LintError("Run card metric keys must be non-empty strings.")
        clean_key = k.strip()
        _check_no_secrets_or_models(clean_key, "metric key")
        if "_" in clean_key:
            _check_no_secrets_or_models(clean_key.replace("_", "-"), "metric key")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise LintError(f"Run card metric '{k}' must be a finite int or float.")
        try:
            numeric_val = float(v)
        except OverflowError as exc:
            raise LintError(f"Run card metric '{k}' exceeds finite float range.") from exc
        if not math.isfinite(numeric_val):
            raise LintError(f"Run card metric '{k}' must be a finite int or float.")
        metrics[clean_key] = v

    drive_url = payload.get("drive_url")
    if drive_url is not None:
        if not isinstance(drive_url, str) or not drive_url.strip():
            raise LintError("Run card 'drive_url' must be a non-empty https:// URL when provided.")
        drive_url = drive_url.strip()
        if "\n" in drive_url or "\r" in drive_url or not drive_url.startswith("https://"):
            raise LintError("Run card 'drive_url' must start with 'https://'.")
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(drive_url):
                raise LintError(f"Rejected drive_url: detected possible secret ({label}).")

    notes = payload.get("notes", "")
    if notes is None:
        notes = ""
    if not isinstance(notes, str):
        raise LintError("Run card 'notes' must be a string.")
    notes = notes.strip()
    if notes:
        _check_no_secrets_or_models(notes, "notes")

    created_at = payload.get("created_at")
    if created_at is None:
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif not isinstance(created_at, str) or compute_age_hours(created_at) is None:
        raise LintError("Run card 'created_at' must be a valid ISO-8601 timestamp string.")

    normalized: dict[str, Any] = {
        "version": 1,
        "project": clean_project,
        "project_slug": project_slug,
        "run_id": run_id,
        "created_at": created_at,
        "metrics": metrics,
        "drive_url": drive_url,
        "notes": notes,
    }
    encoded = json.dumps(normalized, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_RUN_CARD_BYTES:
        raise LintError(
            f"Run card JSON exceeds maximum size of {MAX_RUN_CARD_BYTES} bytes (got {len(encoded)} bytes)."
        )
    return normalized


def resolve_timezone(tz_spec: str | None = None) -> tzinfo:
    """Resolve explicit HANDOFF_TZ (±HH:MM or IANA zone) or system local timezone."""
    raw = (tz_spec if tz_spec is not None else os.environ.get("HANDOFF_TZ", "")).strip()
    if not raw:
        return datetime.now().astimezone().tzinfo or timezone.utc
    offset_match = OFFSET_TZ_RE.match(raw)
    if offset_match:
        sign = 1 if offset_match.group(1) == "+" else -1
        hours = int(offset_match.group(2))
        minutes = int(offset_match.group(3))
        if hours > 23 or minutes > 59:
            raise LintError(f"Invalid HANDOFF_TZ offset '{raw}'.")
        return timezone(sign * timedelta(hours=hours, minutes=minutes))
    try:
        return ZoneInfo(raw)
    except ZoneInfoNotFoundError as exc:
        raise LintError(f"Invalid HANDOFF_TZ timezone '{raw}'.") from exc


def format_obsidian_timestamp(now: datetime | None = None, tz_spec: str | None = None) -> str:
    """Format a datetime as 'YYYY-MM-DD HH:MM ±HH:MM' in the active timezone."""
    tz = resolve_timezone(tz_spec)
    current = now.astimezone(tz) if now else datetime.now(tz)
    offset = current.strftime("%z")
    tz_str = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "+00:00"
    return f"{current.strftime('%Y-%m-%d %H:%M')} {tz_str}"


def _strip_line_breaks(raw: str) -> str:
    """Normalize ASCII and Unicode line/paragraph separators to single spaces."""
    return LINE_SEP_RE.sub(" ", raw).strip()


def _format_yaml_value(raw: str) -> str:
    """Format a scalar string safely for single-line YAML frontmatter."""
    cleaned = _strip_line_breaks(raw)
    if not cleaned:
        return '""'
    needs_quotes = (
        any(ch in cleaned for ch in (":", "#", '"', "'"))
        or cleaned[0] in "-?*&!|>{}[]%@"
    )
    if not needs_quotes:
        return cleaned
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _upsert_frontmatter(
    content: str,
    managed_fields: dict[str, str],
    default_fields: dict[str, str],
    order: tuple[str, ...],
) -> str:
    """Update or insert YAML frontmatter keys while preserving unrelated keys."""
    match = FRONTMATTER_RE.match(content)
    if not match:
        ordered = [
            (k, managed_fields[k] if k in managed_fields else default_fields[k])
            for k in order
        ]
        header_lines = [f"{k}: {v}" for k, v in ordered]
        return "---\n" + "\n".join(header_lines) + "\n---\n\n" + content.lstrip("\r\n")

    raw_fm = match.group(1)
    body = content[match.end() :].lstrip("\r\n")
    seen: set[str] = set()
    new_lines: list[str] = []

    for line in FRONTMATTER_LINE_SPLIT_RE.split(raw_fm):
        key_match = re.match(r"^([A-Za-z0-9_-]+)\s*:", line)
        if key_match:
            key = key_match.group(1)
            if key in managed_fields:
                new_lines.append(f"{key}: {managed_fields[key]}")
                seen.add(key)
                continue
            if key in default_fields:
                seen.add(key)
        new_lines.append(line)

    for key in order:
        if key not in seen:
            val = managed_fields[key] if key in managed_fields else default_fields[key]
            new_lines.append(f"{key}: {val}")

    return "---\n" + "\n".join(new_lines) + "\n---\n\n" + body


def ensure_frontmatter(
    content: str,
    status: NoteStatus = "draft",
    source: str = "web-planner",
    now: datetime | None = None,
) -> str:
    """Ensure YAML frontmatter contains status, updated (local/HANDOFF_TZ offset), and source."""
    if status not in ALLOWED_STATUSES:
        raise LintError(f"Invalid status '{status}'. Must be one of: {sorted(ALLOWED_STATUSES)}.")

    updated_str = format_obsidian_timestamp(now=now)
    clean_source = _strip_line_breaks(source or "web-planner") or "web-planner"
    return _upsert_frontmatter(
        content,
        managed_fields={"status": status, "updated": updated_str},
        default_fields={"source": _format_yaml_value(clean_source)},
        order=("status", "updated", "source"),
    )


def ensure_inbox_frontmatter(
    content: str,
    *,
    project: str,
    project_slug: str,
    title: str,
    status: NoteStatus = "draft",
    source: str = "web-planner",
    now: datetime | None = None,
) -> str:
    """Ensure YAML frontmatter for v2 `_Inbox/` plans includes project, project_slug, title, status, updated, source."""
    if status not in ALLOWED_STATUSES:
        raise LintError(f"Invalid status '{status}'. Must be one of: {sorted(ALLOWED_STATUSES)}.")

    updated_str = format_obsidian_timestamp(now=now)
    clean_source = _strip_line_breaks(source or "web-planner") or "web-planner"
    return _upsert_frontmatter(
        content,
        managed_fields={
            "project": _format_yaml_value(project),
            "project_slug": project_slug,
            "title": _format_yaml_value(title),
            "status": status,
            "updated": updated_str,
        },
        default_fields={"source": _format_yaml_value(clean_source)},
        order=("project", "project_slug", "title", "status", "updated", "source"),
    )


def parse_frontmatter_fields(content: str) -> dict[str, str]:
    """Parse top-level `key: value` scalar fields from YAML frontmatter."""
    match = FRONTMATTER_RE.match(content)
    if not match:
        return {}
    fields: dict[str, str] = {}
    for line in FRONTMATTER_LINE_SPLIT_RE.split(match.group(1)):
        kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not kv:
            continue
        key = kv.group(1).strip()
        val = kv.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        fields[key] = val
    return fields


def compute_age_hours(updated_str: str | None, now: datetime | None = None) -> float | None:
    """Parse Obsidian or ISO-8601 timestamp string and return non-negative age in hours."""
    if not updated_str or not isinstance(updated_str, str):
        return None
    raw = updated_str.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M %z", "%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    ref = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    delta_hours = max(0.0, (ref - parsed.astimezone(timezone.utc)).total_seconds() / 3600.0)
    return round(delta_hours, 2)


def ensure_snapshot_frontmatter(
    content: str,
    *,
    project: str,
    project_slug: str,
    tag: str,
    git_sha: str | None = None,
    source: str = "antigravity",
    now: datetime | None = None,
) -> str:
    """Ensure YAML frontmatter for v2 `_Snapshots/` 1-page project summaries."""
    valid_tag = validate_tag(tag)
    if not valid_tag:
        raise LintError("Snapshot requires a valid 2-5 uppercase letter tag.")
    updated_str = format_obsidian_timestamp(now=now)
    clean_sha = _strip_line_breaks(git_sha or "unknown") or "unknown"
    clean_source = _strip_line_breaks(source or "antigravity") or "antigravity"
    return _upsert_frontmatter(
        content,
        managed_fields={
            "project": _format_yaml_value(project),
            "project_slug": project_slug,
            "tag": valid_tag,
            "git_sha": _format_yaml_value(clean_sha),
            "status": "active",
            "updated": updated_str,
        },
        default_fields={"source": _format_yaml_value(clean_source)},
        order=("project", "project_slug", "tag", "git_sha", "status", "updated", "source"),
    )


def should_create_notebook_source(
    existing_sources: list[dict[str, Any]],
    display_name: str,
) -> bool:
    """Return True only if no existing Notebook source shares the same normalized title."""
    target = display_name.strip().casefold()
    if not target:
        raise LintError("Notebook source display_name must be non-empty.")
    for src in existing_sources:
        existing_title = str(src.get("displayName", "")).strip().casefold()
        if existing_title == target:
            return False
    return True


def classify_inbox_consumer(fields: dict[str, str] | None) -> str:
    """Classify an inbox plan's owning consumer for zero-collision shared polling.

    Returns one of: ``"skip_loop"``, ``"bcb"``, ``"manual"``, or ``"antigravity"``.
    """
    norm = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (fields or {}).items()
        if str(k).strip()
    }
    for loop_key in LOOP_GUARD_FIELDS:
        if norm.get(loop_key):
            return "skip_loop"

    handler = norm.get("handler", "").lower()
    target_bot = norm.get("target_bot", "")
    if handler == "bcb" or (target_bot and handler != "antigravity"):
        return "bcb"
    if handler == "manual":
        return "manual"
    return "antigravity"


def _read_hub_utf8(path: Path, rel: str, errors: list[str]) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        errors.append(f"{rel}: unreadable file ({exc}).")
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"{rel}: invalid UTF-8 encoding ({exc}).")
        return None


def _validate_hub_inbox_file(path: Path, slug: str, rel: str, errors: list[str]) -> None:
    if not INBOX_HUB_BASENAME_RE.fullmatch(path.name) or not DATETIME_SUFFIX_RE.search(path.stem):
        errors.append(
            f"{rel}: inbox filename must use lowercase '.md', start alphanumeric, and end with '-YYYYMMDD-HHMM.md' (or '-YYYYMMDD-HHMM-NN.md')."
        )
        return

    text = _read_hub_utf8(path, rel, errors)
    if text is None:
        return

    try:
        validate_content(text)
    except LintError as exc:
        errors.append(f"{rel}: {exc}")

    fm_match = FRONTMATTER_RE.match(text)
    if not fm_match:
        errors.append(f"{rel}: missing required YAML frontmatter block.")
        return

    if UNICODE_LINE_SEP_RE.search(fm_match.group(1)):
        errors.append(f"{rel}: disallowed Unicode line/paragraph separator in frontmatter.")

    raw_fields = parse_frontmatter_fields(text)
    norm = {k.strip().lower(): v for k, v in raw_fields.items()}
    for key in ROUTING_CHECK_FIELDS:
        if key in norm and LINE_SEP_RE.search(norm[key]):
            errors.append(f"{rel}: control line break in routing field '{key}'.")

    file_slug = norm.get("project_slug", "").strip()
    if not file_slug:
        errors.append(f"{rel}: frontmatter missing required 'project_slug'.")
    elif file_slug != slug:
        errors.append(f"{rel}: frontmatter project_slug '{file_slug}' != folder '{slug}'.")

    handler = norm.get("handler", "").strip().lower()
    if handler and handler not in VALID_HANDLERS:
        errors.append(f"{rel}: invalid handler '{handler}'.")

    target_bot = norm.get("target_bot", "").strip()
    if target_bot and not BOT_NAME_RE.fullmatch(target_bot):
        errors.append(f"{rel}: invalid target_bot '{target_bot}'.")

    for runner_key in ("runner", "executor_preference"):
        runner_val = norm.get(runner_key, "").strip().lower()
        if runner_val and runner_val not in VALID_RUNNERS:
            errors.append(f"{rel}: invalid {runner_key} '{runner_val}'.")

    task_id = norm.get("task_id", "").strip()
    if task_id and (len(task_id) > 128 or any(ch.isspace() for ch in task_id)):
        errors.append(f"{rel}: invalid task_id (must be <= 128 chars with no whitespace).")

    status = norm.get("status", "").strip().lower()
    valid_statuses = ALLOWED_STATUSES | NON_EXECUTABLE_INBOX_STATUSES
    if status and status not in valid_statuses:
        errors.append(f"{rel}: invalid status '{status}'.")


def _validate_hub_snapshot_file(path: Path, slug: str, rel: str, errors: list[str]) -> None:
    text = _read_hub_utf8(path, rel, errors)
    if text is None:
        return
    try:
        validate_snapshot_content(text)
    except LintError as exc:
        errors.append(f"{rel}: {exc}")
        return
    norm = {k.strip().lower(): v for k, v in parse_frontmatter_fields(text).items()}
    snap_slug = norm.get("project_slug", "").strip()
    if snap_slug and snap_slug != slug:
        errors.append(f"{rel}: frontmatter project_slug '{snap_slug}' != folder '{slug}'.")


def _validate_hub_run_file(path: Path, slug: str, rel: str, errors: list[str]) -> None:
    try:
        validate_run_filename(path.name)
    except LintError as exc:
        errors.append(f"{rel}: {exc}")
        return
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        errors.append(f"{rel}: unreadable file ({exc}).")
        return
    if len(raw_bytes) > MAX_RUN_CARD_BYTES:
        errors.append(
            f"{rel}: exceeds maximum size of {MAX_RUN_CARD_BYTES} bytes (got {len(raw_bytes)} bytes)."
        )
        return
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"{rel}: invalid JSON run card ({exc}).")
        return
    try:
        validate_run_card(payload)
    except LintError as exc:
        errors.append(f"{rel}: {exc}")
        return
    explicit_slug = payload.get("project_slug")
    if isinstance(explicit_slug, str) and explicit_slug.strip() and explicit_slug.strip() != slug:
        errors.append(f"{rel}: project_slug '{explicit_slug.strip()}' != folder '{slug}'.")


def validate_hub_tree(hub_root: str | Path) -> dict[str, Any]:
    """Read-only lint check for private Hub `projects/<slug>/{inbox,snapshot.md,runs}` trees."""
    root = Path(hub_root)
    projects_dir = root / "projects"
    checked = {"inbox": 0, "snapshots": 0, "runs": 0}
    errors: list[str] = []

    if not projects_dir.is_dir():
        return {
            "ok": False,
            "checked": checked,
            "errors": ["Missing 'projects/' directory in hub root."],
        }

    for proj_dir in sorted(projects_dir.iterdir(), key=lambda p: p.name):
        if not proj_dir.is_dir():
            continue
        slug = proj_dir.name
        if slug == "old" or not SLUG_RE.fullmatch(slug):
            errors.append(f"projects/{slug}: invalid project directory slug.")
            continue

        inbox_dir = proj_dir / "inbox"
        if inbox_dir.is_dir():
            for plan_path in sorted(inbox_dir.iterdir(), key=lambda p: p.name):
                if plan_path.is_dir() or plan_path.name == ".gitkeep":
                    continue
                checked["inbox"] += 1
                _validate_hub_inbox_file(plan_path, slug, f"projects/{slug}/inbox/{plan_path.name}", errors)

        snap_path = proj_dir / "snapshot.md"
        if snap_path.is_file():
            checked["snapshots"] += 1
            _validate_hub_snapshot_file(snap_path, slug, f"projects/{slug}/snapshot.md", errors)

        runs_dir = proj_dir / "runs"
        if runs_dir.is_dir():
            for run_path in sorted(runs_dir.iterdir(), key=lambda p: p.name):
                if run_path.is_dir() or run_path.name == ".gitkeep":
                    continue
                checked["runs"] += 1
                _validate_hub_run_file(run_path, slug, f"projects/{slug}/runs/{run_path.name}", errors)

    return {"ok": len(errors) == 0, "checked": checked, "errors": errors}
