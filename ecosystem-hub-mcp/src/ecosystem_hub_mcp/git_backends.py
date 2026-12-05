"""Zero-server GitHub (`1A-github`) and Hugging Face Dataset (`1A-hf`) hub backends.

Both backends organize files cleanly per project inside a dedicated private hub repo:
    projects/INDEX.md
    projects/<project-slug>/snapshot.md
    projects/<project-slug>/inbox/<title>-YYYYMMDD-HHMM.md
    projects/<project-slug>/inbox/old/<archived>.md
    projects/<project-slug>/runs/<run-card>.json
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from .linter import (
    DATETIME_SUFFIX_RE,
    LINE_SEP_RE,
    LintError,
    format_obsidian_timestamp,
    parse_frontmatter_fields,
    slugify_segment,
    validate_inbox_filename,
    validate_run_filename,
    validate_snapshot_content,
)
from .storage import _archive_name

REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
REMOTE_PROJECT_INBOX_RE = re.compile(
    r"^projects/([a-z0-9][a-z0-9-]{0,63})/inbox/([A-Za-z0-9][A-Za-z0-9 _.-]*\.md)$"
)
REMOTE_PROJECT_INBOX_OLD_RE = re.compile(
    r"^projects/([a-z0-9][a-z0-9-]{0,63})/inbox/old/([^/]+\.md)$"
)
REMOTE_PROJECT_SNAPSHOT_RE = re.compile(
    r"^projects/([a-z0-9][a-z0-9-]{0,63})/snapshot\.md$"
)
REMOTE_PROJECT_RUN_RE = re.compile(
    r"^projects/([a-z0-9][a-z0-9-]{0,63})/runs/([A-Za-z0-9][A-Za-z0-9._-]*\.json)$"
)
INDEX_ROW_RE = re.compile(
    r"^\|\s*(?P<project>[^|]+?)\s*\|\s*\[`projects/(?P<slug>[a-z0-9-]+)/`\]\([^)]+\)\s*\|\s*(?P<tag>[^|]*?)\s*\|\s*(?P<sha>[^|]*?)\s*\|\s*(?P<updated>[^|]*?)\s*\|$"
)


@dataclass(frozen=True)
class HTTPResponse:
    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


HTTPTransport = Callable[[str, str, dict[str, str], bytes | None], HTTPResponse]


def _url_origin(url: str) -> tuple[str, str, int | None]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return scheme, host, port


class _CrossOriginStripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization when HTTP redirects cross scheme, host, or port boundaries."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and _url_origin(req.full_url) != _url_origin(new_req.full_url):
            for hdr_dict in (new_req.headers, new_req.unredirected_hdrs):
                for key in [k for k in hdr_dict if k.lower() == "authorization"]:
                    del hdr_dict[key]
        return new_req


def _default_http_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    data: bytes | None = None,
) -> HTTPResponse:
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    opener = urllib.request.build_opener(_CrossOriginStripAuthRedirectHandler())
    try:
        with opener.open(req, timeout=30) as resp:
            headers_lc = {k.lower(): v for k, v in resp.headers.items()} if resp.headers else {}
            return HTTPResponse(status=resp.status, body=resp.read(), headers=headers_lc)
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp is not None else b""
        headers_lc = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return HTTPResponse(status=exc.code, body=body, headers=headers_lc)
    except urllib.error.URLError as exc:
        raise LintError(f"Network error contacting remote hub {url}: {exc.reason}") from exc


def _validate_repo_id(repo: str, label: str) -> str:
    clean = repo.strip() if isinstance(repo, str) else ""
    if not clean or ".." in clean or not REPO_ID_RE.fullmatch(clean):
        raise LintError(f"{label} must match '<owner>/<repo>' without '..' segments.")
    return clean


def _validate_branch(branch: str) -> str:
    clean = branch.strip() if isinstance(branch, str) else ""
    if not clean or ".." in clean or clean.startswith("-") or clean.endswith("/") or "//" in clean or not BRANCH_RE.fullmatch(clean):
        raise LintError(f"Invalid git branch name '{branch}'.")
    return clean


def _safe_quote_path(rel_path: str) -> str:
    return urllib.parse.quote(rel_path, safe="/")


def _remote_title_to_slug(raw_filename: str) -> str:
    stem = raw_filename[:-3] if raw_filename.lower().endswith(".md") else raw_filename
    cleaned = re.sub(r"[^a-z0-9]+", "-", stem.strip().lower()).strip("-")
    if not cleaned or cleaned == "old":
        raise LintError(f"Invalid inbox filename '{raw_filename}'.")
    if len(cleaned) > 64:
        suffix_match = DATETIME_SUFFIX_RE.search(cleaned)
        if suffix_match:
            suffix = suffix_match.group(0)
            max_prefix = 64 - len(suffix)
            prefix = cleaned[: suffix_match.start()][:max_prefix].rstrip("-")
            cleaned = f"{prefix}{suffix}" if prefix else f"plan{suffix}"
        else:
            cleaned = cleaned[:64].rstrip("-")
    if not cleaned or cleaned == "old":
        raise LintError(f"Invalid inbox filename '{raw_filename}'.")
    return cleaned


def _disambiguate_title_slug(
    proj_slug: str,
    title_slug: str,
    raw_name: str,
    canonical_map: dict[str, str],
) -> str:
    candidate = title_slug
    attempt = 0
    suffix_match = DATETIME_SUFFIX_RE.search(title_slug)
    dt_suffix = suffix_match.group(0) if suffix_match else ""
    base = title_slug[: suffix_match.start()] if suffix_match else title_slug

    while f"{proj_slug}__{candidate}.md" in canonical_map:
        seed = raw_name if attempt == 0 else f"{raw_name}#{attempt}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
        if dt_suffix:
            max_base = 64 - 1 - len(digest) - len(dt_suffix)
            trimmed = base[:max_base].rstrip("-")
            candidate = f"{trimmed}-{digest}{dt_suffix}" if trimmed else f"{digest}{dt_suffix}"
        else:
            max_base = 64 - 1 - len(digest)
            trimmed = base[:max_base].rstrip("-")
            candidate = f"{trimmed}-{digest}" if trimmed else digest
        attempt += 1
    return candidate


def _gh_binary_candidates() -> list[str]:
    """Return executable `gh` candidates across PATH and standard install locations."""
    candidates: list[str] = []
    seen: set[str] = set()
    on_path = shutil.which("gh")
    if on_path:
        candidates.append(on_path)
        seen.add(on_path)
    fallbacks = ["/usr/bin/gh", "/usr/local/bin/gh", "/opt/homebrew/bin/gh"]
    if os.name == "nt":
        fallbacks.append(r"C:\Program Files\GitHub CLI\gh.exe")
    for cand in fallbacks:
        if cand in seen:
            continue
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            candidates.append(cand)
            seen.add(cand)
    return candidates


def _resolve_github_token(explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    for gh_bin in _gh_binary_candidates():
        try:
            proc = subprocess.run(
                [gh_bin, "auth", "token"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
    raise LintError(
        "GitHub authentication required for 1A-github: run 'gh auth login' or set GITHUB_TOKEN / GH_TOKEN."
    )


def _resolve_hf_token(explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    for env_key in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    hf_home = os.environ.get("HF_HOME", "").strip()
    candidates = [
        Path(hf_home).expanduser() / "token" if hf_home else None,
        Path.home() / ".cache" / "huggingface" / "token",
    ]
    for path in candidates:
        if path and path.is_file():
            tok = path.read_text(encoding="utf-8").strip()
            if tok:
                return tok
    raise LintError(
        "Hugging Face authentication required for 1A-hf: set HF_TOKEN or log in via 'hf auth login'."
    )


def _sanitize_cell(value: str) -> str:
    cleaned = LINE_SEP_RE.sub(" ", value)
    return re.sub(r"[|`]+", " ", cleaned).strip()


def render_projects_index(
    existing_markdown: str | None,
    *,
    project: str,
    project_slug: str,
    tag: str,
    git_sha: str | None,
    updated: str,
) -> str:
    """Upsert `project_slug` into `projects/INDEX.md` so web planners discover exact subfolders."""
    valid_slug = slugify_segment(project_slug, "project_slug")
    rows: dict[str, tuple[str, str, str, str]] = {}
    if existing_markdown:
        for line in re.split(r"\r?\n", existing_markdown):
            m = INDEX_ROW_RE.match(line.strip())
            if m:
                rows[m.group("slug")] = (
                    _sanitize_cell(m.group("project")) or m.group("slug"),
                    _sanitize_cell(m.group("tag")) or "-",
                    _sanitize_cell(m.group("sha")) or "unknown",
                    _sanitize_cell(m.group("updated")) or format_obsidian_timestamp(),
                )

    clean_proj = _sanitize_cell(project) or valid_slug
    clean_tag = _sanitize_cell(tag) or "-"
    clean_sha = _sanitize_cell(git_sha or "unknown") or "unknown"
    clean_updated = _sanitize_cell(updated) or format_obsidian_timestamp()
    rows[valid_slug] = (clean_proj, clean_tag, clean_sha, clean_updated)

    lines = [
        "# Ecosystem Hub Projects Index",
        "",
        "Web planners: read this index first to match exact `projects/<project-slug>/` folders.",
        "Handoff files inside `inbox/` should use a `-YYYYMMDD-HHMM` datetime suffix so latest plans sort clearly.",
        "",
        "| Project | Subfolder | Tag | Git SHA | Updated |",
        "| :--- | :--- | :---: | :--- | :--- |",
    ]
    for slug in sorted(rows):
        proj_name, row_tag, row_sha, row_upd = rows[slug]
        lines.append(
            f"| {proj_name} | [`projects/{slug}/`]({slug}/snapshot.md) | `{row_tag}` | `{row_sha}` | {row_upd} |"
        )
    lines.append("")
    return "\n".join(lines)


def _extract_index_metadata(project_slug: str, content: str) -> tuple[str, str, str | None, str]:
    fields = parse_frontmatter_fields(content)
    project = fields.get("project", "").strip() or project_slug
    tag = fields.get("tag", "").strip() or "-"
    git_sha = fields.get("git_sha", "").strip() or None
    updated = fields.get("updated", "").strip() or format_obsidian_timestamp()
    return project, tag, git_sha, updated


def _decode_json(resp: HTTPResponse, context: str) -> Any:
    try:
        return json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LintError(f"Invalid JSON from {context} (HTTP {resp.status}).") from exc


class _ProjectTreeHubBase:
    """Shared per-project folder mapping and `_Runs/` logic for GitHub and HF Dataset repos."""

    backend_name: str = "git-hub"

    def __init__(self, repo: str, *, branch: str = "main", transport: HTTPTransport | None = None) -> None:
        self.repo = _validate_repo_id(repo, "hub_repo")
        self.branch = _validate_branch(branch)
        self._transport: HTTPTransport = transport or _default_http_transport
        self._inbox_paths: dict[str, str] = {}

    def _list_repo_files(self) -> list[str]:
        raise NotImplementedError

    def _read_text_file(self, rel_path: str) -> str | None:
        raise NotImplementedError

    def list_notes(self, tag: str | None = None) -> list[str]:
        return []

    def read_note(self, filename: str) -> str:
        raise FileNotFoundError(f"Tagged root note '{filename}' is not stored in remote project-tree hub.")

    def save_note(self, filename: str, content: str) -> str:
        raise LintError("Remote project-tree hubs only store per-project `projects/<slug>/inbox/` plans.")

    def archive_note(self, filename: str) -> str:
        raise FileNotFoundError(f"Tagged root note '{filename}' is not stored in remote project-tree hub.")

    def list_inbox_plans(self, project_slug: str | None = None) -> list[str]:
        target_slug = slugify_segment(project_slug, "project_slug") if project_slug else None
        canonical_map: dict[str, str] = {}
        for path in sorted(self._list_repo_files()):
            m = REMOTE_PROJECT_INBOX_RE.match(path)
            if not m:
                continue
            slug, raw_name = m.group(1), m.group(2)
            if slug == "old" or target_slug and slug != target_slug:
                continue
            try:
                title_slug = _remote_title_to_slug(raw_name)
            except LintError:
                continue
            title_slug = _disambiguate_title_slug(slug, title_slug, raw_name, canonical_map)
            canonical = f"{slug}__{title_slug}.md"
            canonical_map[canonical] = path
        if target_slug is None:
            self._inbox_paths = dict(canonical_map)
        else:
            prefix = f"{target_slug}__"
            self._inbox_paths = {
                k: v for k, v in self._inbox_paths.items() if not k.startswith(prefix)
            }
            self._inbox_paths.update(canonical_map)
        return sorted(canonical_map)

    def _resolve_inbox_remote_path(self, filename: str) -> tuple[str, str, str]:
        proj_slug, title_slug = validate_inbox_filename(filename)
        remote_path = self._inbox_paths.get(filename)
        if not remote_path:
            # Refresh tree mapping in case caller did not run list_inbox_plans() first.
            self.list_inbox_plans(proj_slug)
            remote_path = self._inbox_paths.get(filename) or f"projects/{proj_slug}/inbox/{title_slug}.md"
        raw_name = remote_path.rsplit("/", 1)[-1]
        return proj_slug, remote_path, raw_name

    def list_snapshots(self) -> list[str]:
        slugs: list[str] = []
        for path in self._list_repo_files():
            m = REMOTE_PROJECT_SNAPSHOT_RE.match(path)
            if m and m.group(1) != "old":
                slugs.append(m.group(1))
        return sorted(set(slugs))

    def read_snapshot(self, project_slug: str) -> str | None:
        valid_slug = slugify_segment(project_slug, "project_slug")
        return self._read_text_file(f"projects/{valid_slug}/snapshot.md")

    def list_run_projects(self) -> list[str]:
        slugs: set[str] = set()
        for path in self._list_repo_files():
            m = REMOTE_PROJECT_RUN_RE.match(path)
            if m:
                slugs.add(m.group(1))
        return sorted(slugs)

    def _list_run_paths(self, project_slug: str) -> list[str]:
        valid_slug = slugify_segment(project_slug, "project_slug")
        paths: list[str] = []
        for path in self._list_repo_files():
            m = REMOTE_PROJECT_RUN_RE.match(path)
            if m and m.group(1) == valid_slug:
                paths.append(path)
        return sorted(paths, reverse=True)

    def count_runs(self, project_slug: str) -> int:
        return len(self._list_run_paths(project_slug))

    def list_runs(self, project_slug: str, limit: int = 10) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        paths = self._list_run_paths(project_slug)[:limit]
        runs: list[dict[str, Any]] = []
        for path in paths:
            raw = self._read_text_file(path)
            if raw is None:
                continue
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    runs.append(parsed)
            except json.JSONDecodeError:
                continue
        return runs


class _GitHubConflictError(LintError):
    """Internal error for optimistic-concurrency HTTP 409/422 conflicts on GitHub PUT."""


class ConcurrentArchiveConflictError(LintError):
    """Raised when a remote inbox plan was already archived or modified concurrently (404/409)."""


class GitHubRepoBackend(_ProjectTreeHubBase):
    """Stores per-project handoffs cleanly in a dedicated private GitHub repository."""

    backend_name = "github"

    def __init__(
        self,
        repo: str,
        *,
        branch: str = "main",
        token: str | None = None,
        transport: HTTPTransport | None = None,
        api_base: str = "https://api.github.com",
        etag_cache_path: str | Path | None = None,
        require_private: bool = False,
    ) -> None:
        super().__init__(repo, branch=branch, transport=transport)
        self.token = _resolve_github_token(token)
        self.api_base = api_base.rstrip("/")
        self.etag_cache_path = Path(etag_cache_path) if etag_cache_path else None
        self.require_private = bool(require_private)
        self._verified_private = False
        self.last_tree_not_modified = False

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "google-ecosystem-handoff-sync",
        }

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> HTTPResponse:
        url = f"{self.api_base}{path}"
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            data = json.dumps(payload).encode("utf-8")
        return self._transport(method, url, headers, data)

    @staticmethod
    def _extract_etag(headers: dict[str, str]) -> str:
        for hdr_name, hdr_val in headers.items():
            if hdr_name.lower() == "etag" and isinstance(hdr_val, str) and hdr_val.strip():
                return hdr_val.strip()
        return ""

    @staticmethod
    def _atomic_write_etag_cache(cache_path: Path, payload: dict[str, Any]) -> None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{cache_path.name}.",
            suffix=".tmp",
            dir=str(cache_path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, indent=2, sort_keys=True))
            os.replace(tmp_name, cache_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def ensure_private_repo(self) -> None:
        """Fail closed if require_private=True and GitHub reports a non-private repository."""
        if not self.require_private or self._verified_private:
            return
        repo_key = f"repo:{self.repo}"
        cached_private_etag: str | None = None
        extra_headers: dict[str, str] | None = None
        if self.etag_cache_path is not None:
            raw_entry = self._load_etag_cache().get(repo_key)
            if (
                isinstance(raw_entry, dict)
                and raw_entry.get("private") is True
                and isinstance(raw_entry.get("etag"), str)
                and raw_entry["etag"].strip()
            ):
                cached_private_etag = raw_entry["etag"].strip()
                extra_headers = {"If-None-Match": cached_private_etag}

        resp = self._request("GET", f"/repos/{self.repo}", extra_headers=extra_headers)
        if resp.status == 304:
            if cached_private_etag is None:
                raise LintError(
                    f"GitHub privacy check returned HTTP 304 for '{self.repo}' without a cached private entry."
                )
            self._verified_private = True
            return
        if resp.status >= 400:
            raise LintError(f"GitHub privacy check failed for '{self.repo}' (HTTP {resp.status}).")
        data = _decode_json(resp, "GitHub repository metadata API")
        if not isinstance(data, dict) or data.get("private") is not True:
            if self.etag_cache_path is not None:
                cache = self._load_etag_cache()
                if repo_key in cache:
                    del cache[repo_key]
                    self._atomic_write_etag_cache(self.etag_cache_path, cache)
            raise LintError(
                f"Refusing auto-pull on non-private GitHub hub '{self.repo}'. "
                "Hub repos MUST be private (or pass --allow-public-hub explicitly for synthetic tests)."
            )
        if self.etag_cache_path is not None:
            resp_etag = self._extract_etag(resp.headers)
            if resp_etag:
                cache = self._load_etag_cache()
                cache[repo_key] = {"etag": resp_etag, "private": True}
                self._atomic_write_etag_cache(self.etag_cache_path, cache)
        self._verified_private = True

    def _etag_cache_key(self) -> str:
        return f"{self.repo}@{self.branch}"

    def _load_etag_cache(self) -> dict[str, dict[str, Any]]:
        if self.etag_cache_path is None or not self.etag_cache_path.is_file():
            return {}
        try:
            raw = json.loads(self.etag_cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save_etag_cache(self, key: str, etag: str, files: list[str]) -> None:
        if self.etag_cache_path is None:
            return
        cache = self._load_etag_cache()
        cache[key] = {"etag": etag, "files": list(files)}
        self._atomic_write_etag_cache(self.etag_cache_path, cache)

    def _invalidate_etag_cache(self) -> None:
        if self.etag_cache_path is None or not self.etag_cache_path.is_file():
            return
        cache = self._load_etag_cache()
        key = self._etag_cache_key()
        if key not in cache:
            return
        del cache[key]
        self._atomic_write_etag_cache(self.etag_cache_path, cache)

    def _list_repo_files(self, *, use_etag: bool = True) -> list[str]:
        self.ensure_private_repo()
        branch_q = urllib.parse.quote(self.branch, safe="")
        cache_key = self._etag_cache_key()
        cached_entry: dict[str, Any] | None = None
        extra_headers: dict[str, str] | None = None
        if use_etag and self.etag_cache_path is not None:
            raw_entry = self._load_etag_cache().get(cache_key)
            if (
                isinstance(raw_entry, dict)
                and isinstance(raw_entry.get("etag"), str)
                and raw_entry["etag"]
                and isinstance(raw_entry.get("files"), list)
                and all(isinstance(p, str) for p in raw_entry["files"])
            ):
                cached_entry = raw_entry
                extra_headers = {"If-None-Match": raw_entry["etag"]}

        resp = self._request(
            "GET",
            f"/repos/{self.repo}/git/trees/{branch_q}?recursive=1",
            extra_headers=extra_headers,
        )
        if resp.status == 304:
            if cached_entry is None:
                raise LintError(f"GitHub tree returned HTTP 304 for '{self.repo}' without a local cache entry.")
            self.last_tree_not_modified = True
            return list(cached_entry["files"])

        self.last_tree_not_modified = False
        if resp.status in (404, 409):
            return []
        if resp.status >= 400:
            raise LintError(f"GitHub tree list failed for '{self.repo}' (HTTP {resp.status}).")
        data = _decode_json(resp, "GitHub tree API")
        tree = data.get("tree", []) if isinstance(data, dict) else []
        files = [
            entry["path"]
            for entry in tree
            if isinstance(entry, dict) and entry.get("type") == "blob" and isinstance(entry.get("path"), str)
        ]
        if self.etag_cache_path is not None:
            resp_etag = self._extract_etag(resp.headers)
            if resp_etag:
                self._save_etag_cache(cache_key, resp_etag, files)
        return files

    def _get_file_and_sha(self, rel_path: str) -> tuple[str, str] | None:
        branch_q = urllib.parse.quote(self.branch, safe="")
        quoted = _safe_quote_path(rel_path)
        resp = self._request("GET", f"/repos/{self.repo}/contents/{quoted}?ref={branch_q}")
        if resp.status == 404:
            return None
        if resp.status >= 400:
            raise LintError(f"GitHub read failed for '{rel_path}' (HTTP {resp.status}).")
        data = _decode_json(resp, "GitHub contents API")
        if not isinstance(data, dict) or not isinstance(data.get("content"), str) or "sha" not in data:
            raise LintError(f"Unexpected GitHub response reading '{rel_path}'.")
        encoding = data.get("encoding")
        if encoding is not None and encoding != "base64":
            raise LintError(f"Unsupported GitHub encoding '{encoding}' reading '{rel_path}'.")
        raw_b64 = data["content"].replace("\r", "").replace("\n", "")
        try:
            text = base64.b64decode(raw_b64, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise LintError(f"Invalid base64 or non-UTF-8 content reading '{rel_path}': {exc}") from exc
        return text, str(data["sha"])

    def _read_text_file(self, rel_path: str) -> str | None:
        loaded = self._get_file_and_sha(rel_path)
        return loaded[0] if loaded is not None else None

    def _put_file(
        self,
        rel_path: str,
        content: str,
        message: str,
        *,
        existing_sha: str | None = None,
        require_sha_match: bool = False,
    ) -> None:
        sha = existing_sha
        if sha is None and not require_sha_match:
            current = self._get_file_and_sha(rel_path)
            if current is not None:
                sha = current[1]
        payload: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if sha:
            payload["sha"] = sha
        quoted = _safe_quote_path(rel_path)
        resp = self._request("PUT", f"/repos/{self.repo}/contents/{quoted}", payload)
        if resp.status == 409 or (resp.status == 422 and require_sha_match and not sha):
            raise _GitHubConflictError(f"GitHub write failed for '{rel_path}' (HTTP {resp.status}).")
        if resp.status >= 400:
            raise LintError(f"GitHub write failed for '{rel_path}' (HTTP {resp.status}).")

    def _delete_file(self, rel_path: str, sha: str, message: str) -> None:
        quoted = _safe_quote_path(rel_path)
        resp = self._request(
            "DELETE",
            f"/repos/{self.repo}/contents/{quoted}",
            {"message": message, "sha": sha, "branch": self.branch},
        )
        if resp.status in (404, 409):
            raise ConcurrentArchiveConflictError(
                f"GitHub archive conflict deleting '{rel_path}' (HTTP {resp.status})."
            )
        if resp.status >= 400:
            raise LintError(f"GitHub archive cleanup failed for '{rel_path}' (HTTP {resp.status}).")

    def read_inbox_plan(self, filename: str) -> str:
        _slug, remote_path, _raw = self._resolve_inbox_remote_path(filename)
        text = self._read_text_file(remote_path)
        if text is None:
            raise FileNotFoundError(f"Inbox plan '{filename}' not found at '{remote_path}'.")
        return text

    def save_inbox_plan(self, filename: str, content: str) -> str:
        self.ensure_private_repo()
        proj_slug, title_slug = validate_inbox_filename(filename)
        _, remote_path, _ = self._resolve_inbox_remote_path(filename)
        self._put_file(remote_path, content, f"handoff(inbox): save {proj_slug}/{title_slug}")
        self._inbox_paths[filename] = remote_path
        self._invalidate_etag_cache()
        return remote_path

    def archive_inbox_plan(self, filename: str) -> str:
        self.ensure_private_repo()
        was_cached = filename in self._inbox_paths
        proj_slug, remote_path, raw_name = self._resolve_inbox_remote_path(filename)
        loaded = self._get_file_and_sha(remote_path)
        if loaded is None:
            self._inbox_paths.pop(filename, None)
            self._invalidate_etag_cache()
            if was_cached:
                raise ConcurrentArchiveConflictError(
                    f"Inbox plan '{filename}' disappeared concurrently from '{remote_path}'."
                )
            raise FileNotFoundError(f"Inbox plan '{filename}' not found at '{remote_path}'.")
        text, orig_sha = loaded

        existing_old: set[str] = set()
        for path in self._list_repo_files(use_etag=False):
            m = REMOTE_PROJECT_INBOX_OLD_RE.match(path)
            if m and m.group(1) == proj_slug:
                existing_old.add(m.group(2))

        archive_name = _archive_name(raw_name, lambda cand: cand in existing_old)
        archive_rel = f"projects/{proj_slug}/inbox/old/{archive_name}"
        # Copy-before-delete guarantees zero data loss on transient failures.
        try:
            self._put_file(archive_rel, text, f"handoff(archive): move {raw_name} to old/")
        except _GitHubConflictError as exc:
            self._invalidate_etag_cache()
            raise ConcurrentArchiveConflictError(str(exc)) from exc
        try:
            self._delete_file(remote_path, orig_sha, f"handoff(archive): remove consumed {raw_name}")
        finally:
            self._inbox_paths.pop(filename, None)
            self._invalidate_etag_cache()
        return archive_rel

    def save_snapshot(self, project_slug: str, content: str) -> dict[str, str | None]:
        self.ensure_private_repo()
        valid_slug = slugify_segment(project_slug, "project_slug")
        validate_snapshot_content(content)
        snap_path = f"projects/{valid_slug}/snapshot.md"
        self._put_file(snap_path, content, f"handoff(snapshot): update {valid_slug}")

        project, tag, git_sha, updated = _extract_index_metadata(valid_slug, content)
        for attempt in range(3):
            loaded_index = self._get_file_and_sha("projects/INDEX.md")
            existing_index = loaded_index[0] if loaded_index is not None else None
            index_sha = loaded_index[1] if loaded_index is not None else None
            new_index = render_projects_index(
                existing_index,
                project=project,
                project_slug=valid_slug,
                tag=tag,
                git_sha=git_sha,
                updated=updated,
            )
            try:
                self._put_file(
                    "projects/INDEX.md",
                    new_index,
                    f"handoff(index): refresh {valid_slug}",
                    existing_sha=index_sha,
                    require_sha_match=True,
                )
                break
            except _GitHubConflictError:
                if attempt == 2:
                    raise
        self._invalidate_etag_cache()
        return {"saved": snap_path, "archived_previous": None, "index_updated": "projects/INDEX.md"}

    def save_run_card(self, project_slug: str, filename: str, json_content: str) -> str:
        self.ensure_private_repo()
        valid_slug = slugify_segment(project_slug, "project_slug")
        clean_name = validate_run_filename(filename)
        run_path = f"projects/{valid_slug}/runs/{clean_name}"
        self._put_file(run_path, json_content, f"handoff(run): log {valid_slug}/{clean_name}")
        self._invalidate_etag_cache()
        return run_path


class HFDatasetBackend(_ProjectTreeHubBase):
    """Stores per-project handoffs cleanly in a private Hugging Face Dataset repository."""

    backend_name = "hf"

    def __init__(
        self,
        repo: str,
        *,
        branch: str = "main",
        token: str | None = None,
        transport: HTTPTransport | None = None,
        hub_base: str = "https://huggingface.co",
    ) -> None:
        super().__init__(repo, branch=branch, transport=transport)
        self.token = _resolve_hf_token(token)
        self.hub_base = hub_base.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "google-ecosystem-handoff-sync",
        }

    def _list_repo_files(self) -> list[str]:
        branch_q = urllib.parse.quote(self.branch, safe="")
        url = f"{self.hub_base}/api/datasets/{self.repo}/tree/{branch_q}/projects?recursive=true"
        resp = self._transport("GET", url, self._headers(), None)
        if resp.status == 404:
            return []
        if resp.status >= 400:
            raise LintError(f"Hugging Face tree list failed for '{self.repo}' (HTTP {resp.status}).")
        data = _decode_json(resp, "Hugging Face tree API")
        if not isinstance(data, list):
            return []
        return [
            entry["path"]
            for entry in data
            if isinstance(entry, dict) and entry.get("type") == "file" and isinstance(entry.get("path"), str)
        ]

    def _read_text_file(self, rel_path: str) -> str | None:
        branch_q = urllib.parse.quote(self.branch, safe="")
        quoted = _safe_quote_path(rel_path)
        url = f"{self.hub_base}/datasets/{self.repo}/resolve/{branch_q}/{quoted}"
        resp = self._transport("GET", url, self._headers(), None)
        if resp.status == 404:
            return None
        if resp.status >= 400:
            raise LintError(f"Hugging Face read failed for '{rel_path}' (HTTP {resp.status}).")
        try:
            return resp.body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LintError(f"Non-UTF-8 content at Hugging Face '{rel_path}'.") from exc

    def _commit_ndjson(
        self,
        summary: str,
        *,
        uploads: list[tuple[str, str]] = (),
        deletes: list[str] = (),
    ) -> None:
        branch_q = urllib.parse.quote(self.branch, safe="")
        url = f"{self.hub_base}/api/datasets/{self.repo}/commit/{branch_q}"
        lines: list[str] = [
            json.dumps({"key": "header", "value": {"summary": summary, "description": ""}})
        ]
        for path, text in uploads:
            b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
            lines.append(
                json.dumps(
                    {
                        "key": "file",
                        "value": {"content": b64, "path": path, "encoding": "base64"},
                    }
                )
            )
        for path in deletes:
            lines.append(json.dumps({"key": "deletedFile", "value": {"path": path}}))

        headers = self._headers()
        headers["Content-Type"] = "application/x-ndjson"
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        resp = self._transport("POST", url, headers, payload)
        if resp.status >= 400:
            raise LintError(f"Hugging Face commit failed for '{self.repo}' (HTTP {resp.status}).")

    def read_inbox_plan(self, filename: str) -> str:
        _slug, remote_path, _raw = self._resolve_inbox_remote_path(filename)
        text = self._read_text_file(remote_path)
        if text is None:
            raise FileNotFoundError(f"Inbox plan '{filename}' not found at '{remote_path}'.")
        return text

    def save_inbox_plan(self, filename: str, content: str) -> str:
        proj_slug, title_slug = validate_inbox_filename(filename)
        _, remote_path, _ = self._resolve_inbox_remote_path(filename)
        self._commit_ndjson(
            f"handoff(inbox): save {proj_slug}/{title_slug}",
            uploads=[(remote_path, content)],
        )
        self._inbox_paths[filename] = remote_path
        return remote_path

    def archive_inbox_plan(self, filename: str) -> str:
        proj_slug, remote_path, raw_name = self._resolve_inbox_remote_path(filename)
        text = self._read_text_file(remote_path)
        if text is None:
            raise FileNotFoundError(f"Inbox plan '{filename}' not found at '{remote_path}'.")

        existing_old: set[str] = set()
        for path in self._list_repo_files():
            m = REMOTE_PROJECT_INBOX_OLD_RE.match(path)
            if m and m.group(1) == proj_slug:
                existing_old.add(m.group(2))

        archive_name = _archive_name(raw_name, lambda cand: cand in existing_old)
        archive_rel = f"projects/{proj_slug}/inbox/old/{archive_name}"
        # Atomic single-commit copy + remove.
        self._commit_ndjson(
            f"handoff(archive): move {raw_name} to old/",
            uploads=[(archive_rel, text)],
            deletes=[remote_path],
        )
        self._inbox_paths.pop(filename, None)
        return archive_rel

    def save_snapshot(self, project_slug: str, content: str) -> dict[str, str | None]:
        valid_slug = slugify_segment(project_slug, "project_slug")
        validate_snapshot_content(content)
        snap_path = f"projects/{valid_slug}/snapshot.md"
        existing_index = self._read_text_file("projects/INDEX.md")
        project, tag, git_sha, updated = _extract_index_metadata(valid_slug, content)
        new_index = render_projects_index(
            existing_index,
            project=project,
            project_slug=valid_slug,
            tag=tag,
            git_sha=git_sha,
            updated=updated,
        )
        self._commit_ndjson(
            f"handoff(snapshot): update {valid_slug} and INDEX.md",
            uploads=[(snap_path, content), ("projects/INDEX.md", new_index)],
        )
        return {"saved": snap_path, "archived_previous": None, "index_updated": "projects/INDEX.md"}

    def save_run_card(self, project_slug: str, filename: str, json_content: str) -> str:
        valid_slug = slugify_segment(project_slug, "project_slug")
        clean_name = validate_run_filename(filename)
        run_path = f"projects/{valid_slug}/runs/{clean_name}"
        self._commit_ndjson(
            f"handoff(run): log {valid_slug}/{clean_name}",
            uploads=[(run_path, json_content)],
        )
        return run_path
