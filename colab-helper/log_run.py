"""Standalone Google Colab Run Card helper for the Unified Hub MCP & Drive ML-Hub."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

MAX_RUN_CARD_BYTES = 16 * 1024
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
HUB_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
LINE_SEP_RE = re.compile(r"[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")

MODEL_RE = re.compile(
    r"\b(deep ?seek|qwen\w*|haiku|sonnet|opus|claude|gemma|mistral|mixtral|"
    r"gpt-?\d\w*|glm-?\d\w*|kimi|minimax|gemini|grok|"
    r"llama(?![-.](cpp|server|bench|cli|quantize)))\b",
    re.I,
)
MARKDOWN_LINK_TARGET_RE = re.compile(r"\]\((?:file|https?)://[^)]+\)")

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


class RunCardError(ValueError):
    """Raised when a Colab Run Card payload fails safety, schema, or size validation."""


def slugify_segment(value: str, field_name: str = "value") -> str:
    """Normalize a project name or run ID to a safe lowercase hyphenated slug."""
    if not isinstance(value, str) or not value.strip():
        raise RunCardError(f"{field_name.capitalize()} must be a non-empty string.")
    if "\x00" in value or "/" in value or "\\" in value or ".." in value:
        raise RunCardError(f"{field_name.capitalize()} must not contain path separators or '..'.")
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    if not slug or slug == "old" or not SLUG_RE.match(slug):
        raise RunCardError(
            f"{field_name.capitalize()} must produce a valid slug matching ^[a-z0-9][a-z0-9-]{{0,63}}$."
        )
    return slug


def _check_text_safety(text: str, field_name: str) -> None:
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise RunCardError(f"Rejected {field_name}: detected possible secret ({label}).")
    prose = MARKDOWN_LINK_TARGET_RE.sub("](LINK)", text)
    match = MODEL_RE.search(prose)
    if match:
        raise RunCardError(
            f"Rejected {field_name}: AI vendor/model name '{match.group(0)}' is not allowed in prose."
        )


def validate_run_card(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a Colab Run Card JSON dictionary (`<= 16,384` bytes)."""
    if not isinstance(payload, dict):
        raise RunCardError("Run card payload must be a JSON object.")

    raw_project = payload.get("project", "")
    project_slug = slugify_segment(raw_project, "project")
    clean_project = LINE_SEP_RE.sub(" ", raw_project).strip()
    _check_text_safety(clean_project, "project")

    run_id = slugify_segment(payload.get("run_id", ""), "run_id")

    raw_metrics = payload.get("metrics")
    if not isinstance(raw_metrics, dict) or not raw_metrics:
        raise RunCardError("metrics must be a non-empty dict of metric names to finite numbers.")
    metrics: dict[str, int | float] = {}
    for k, v in raw_metrics.items():
        if not isinstance(k, str) or not k.strip():
            raise RunCardError("metric keys must be non-empty strings.")
        clean_key = k.strip()
        _check_text_safety(clean_key, "metric key")
        if "_" in clean_key:
            _check_text_safety(clean_key.replace("_", "-"), "metric key")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise RunCardError(f"metric '{k}' must be a finite int or float.")
        try:
            numeric_val = float(v)
        except OverflowError as exc:
            raise RunCardError(f"metric '{k}' exceeds finite float range.") from exc
        if not math.isfinite(numeric_val):
            raise RunCardError(f"metric '{k}' must be a finite int or float.")
        metrics[clean_key] = v

    drive_url = payload.get("drive_url")
    if drive_url is not None:
        if not isinstance(drive_url, str) or not drive_url.strip():
            raise RunCardError("drive_url must be a non-empty https:// URL when provided.")
        drive_url = drive_url.strip()
        if "\n" in drive_url or "\r" in drive_url or not drive_url.startswith("https://"):
            raise RunCardError("drive_url must start with 'https://'.")
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(drive_url):
                raise RunCardError(f"Rejected drive_url: detected possible secret ({label}).")

    notes = payload.get("notes", "")
    if notes is None:
        notes = ""
    if not isinstance(notes, str):
        raise RunCardError("notes must be a string.")
    notes = notes.strip()
    if notes:
        _check_text_safety(notes, "notes")

    created_at = payload.get("created_at")
    if created_at is None:
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif isinstance(created_at, str):
        raw_ts = created_at.strip()
        if raw_ts.endswith("Z"):
            raw_ts = raw_ts[:-1] + "+00:00"
        try:
            datetime.fromisoformat(raw_ts)
        except ValueError as exc:
            raise RunCardError("created_at must be a valid ISO-8601 timestamp.") from exc
    else:
        raise RunCardError("created_at must be a valid ISO-8601 timestamp.")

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
        raise RunCardError(
            f"Run card exceeds maximum size of {MAX_RUN_CARD_BYTES} bytes (got {len(encoded)})."
        )
    return normalized


def _atomic_write_text(dest_path: str, text: str) -> None:
    dest_dir = os.path.dirname(dest_path)
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".run-card-", suffix=".tmp", dir=dest_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _validate_repo_and_branch(repo: str, branch: str, label: str) -> tuple[str, str]:
    clean_repo = repo.strip()
    if ".." in clean_repo or not HUB_REPO_RE.fullmatch(clean_repo):
        raise RunCardError(f"{label} must match '<owner>/<repo>' without '..' segments.")
    clean_branch = branch.strip()
    if (
        not clean_branch
        or ".." in clean_branch
        or clean_branch.startswith("-")
        or clean_branch.endswith("/")
        or "//" in clean_branch
        or not BRANCH_RE.fullmatch(clean_branch)
    ):
        raise RunCardError(f"Invalid branch name '{branch}'.")
    return clean_repo, clean_branch


def _resolve_token(explicit: str | None, env_keys: tuple[str, ...], file_candidates: tuple[Path, ...] = ()) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    for key in env_keys:
        val = os.environ.get(key, "").strip()
        if val:
            return val
    for path in file_candidates:
        if path.is_file():
            tok = path.read_text(encoding="utf-8").strip()
            if tok:
                return tok
    return None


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


def _default_http_call(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    opener = urllib.request.build_opener(_CrossOriginStripAuthRedirectHandler())
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if exc.fp is not None else b""
    except urllib.error.URLError as exc:
        raise RunCardError(f"Network error contacting {url}: {exc.reason}") from exc


def log_run(
    *,
    project: str,
    run_id: str,
    metrics: dict[str, int | float],
    bucket: str | None = None,
    drive_dir: str | None = None,
    github_repo: str | None = None,
    hf_repo: str | None = None,
    branch: str = "main",
    github_token: str | None = None,
    hf_token: str | None = None,
    drive_url: str | None = None,
    notes: str = "",
    runs_prefix: str = "_Runs",
    authenticate_colab: bool = True,
    gcs_client: Any = None,
    http_opener: Any = None,
) -> dict[str, Any]:
    """Validate and upload a Colab Run Card to GitHub, Hugging Face, GCS, and/or Drive."""
    clean_bucket = bucket.strip() if isinstance(bucket, str) and bucket.strip() else None
    clean_drive = drive_dir.strip() if isinstance(drive_dir, str) and drive_dir.strip() else None
    clean_github = github_repo.strip() if isinstance(github_repo, str) and github_repo.strip() else None
    clean_hf = hf_repo.strip() if isinstance(hf_repo, str) and hf_repo.strip() else None
    if not any((clean_bucket, clean_drive, clean_github, clean_hf)):
        raise RunCardError(
            "Provide at least one destination: 'github_repo', 'hf_repo', 'bucket' (GCS), or 'drive_dir' (Drive)."
        )

    clean_prefix = runs_prefix.strip("/")
    if not clean_prefix or ".." in clean_prefix or "/" in clean_prefix:
        raise RunCardError("runs_prefix must be a single relative directory name.")

    normalized = validate_run_card(
        {
            "project": project,
            "run_id": run_id,
            "metrics": metrics,
            "drive_url": drive_url,
            "notes": notes,
        }
    )

    ts_utc = datetime.fromisoformat(normalized["created_at"].replace("Z", "+00:00")).astimezone(
        timezone.utc
    )
    filename = f"{ts_utc.strftime('%Y%m%dT%H%M%SZ')}-{normalized['run_id']}.json"

    json_text = json.dumps(normalized, indent=2, ensure_ascii=False) + "\n"
    if len(json_text.encode("utf-8")) > MAX_RUN_CARD_BYTES:
        json_text = json.dumps(normalized, separators=(",", ":"), ensure_ascii=False) + "\n"

    http_call = http_opener or _default_http_call
    gcs_uri: str | None = None
    drive_path: str | None = None
    github_url: str | None = None
    hf_url: str | None = None

    if clean_github:
        gh_repo, gh_branch = _validate_repo_and_branch(clean_github, branch, "github_repo")
        gh_tok = _resolve_token(github_token, ("GITHUB_TOKEN", "GH_TOKEN"))
        if not gh_tok:
            raise RunCardError("GitHub run logging requires github_token or GITHUB_TOKEN / GH_TOKEN.")
        rel_path = f"projects/{normalized['project_slug']}/runs/{filename}"
        quoted_path = urllib.parse.quote(rel_path, safe="/")
        api_url = f"https://api.github.com/repos/{gh_repo}/contents/{quoted_path}"
        gh_headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {gh_tok}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "google-ecosystem-colab-log-run",
        }
        payload_dict: dict[str, Any] = {
            "message": f"handoff(run): log {normalized['project_slug']}/{filename}",
            "content": base64.b64encode(json_text.encode("utf-8")).decode("ascii"),
            "branch": gh_branch,
        }
        payload = json.dumps(payload_dict).encode("utf-8")
        status, _ = http_call("PUT", api_url, gh_headers, payload)
        if status in (409, 422):
            branch_q = urllib.parse.quote(gh_branch, safe="")
            get_headers = {
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {gh_tok}",
                "User-Agent": "google-ecosystem-colab-log-run",
            }
            get_status, get_body = http_call("GET", f"{api_url}?ref={branch_q}", get_headers, None)
            if get_status < 400:
                try:
                    existing_meta = json.loads(get_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    existing_meta = None
                existing_sha = existing_meta.get("sha") if isinstance(existing_meta, dict) else None
                if isinstance(existing_sha, str) and existing_sha.strip():
                    payload_dict["sha"] = existing_sha.strip()
                    retry_payload = json.dumps(payload_dict).encode("utf-8")
                    status, _ = http_call("PUT", api_url, gh_headers, retry_payload)
        if status >= 400:
            raise RunCardError(f"GitHub run upload failed for '{gh_repo}' (HTTP {status}).")
        github_url = f"https://github.com/{gh_repo}/blob/{gh_branch}/{rel_path}"

    if clean_hf:
        hf_repo_id, hf_branch = _validate_repo_and_branch(clean_hf, branch, "hf_repo")
        hf_home = os.environ.get("HF_HOME", "").strip()
        hf_files = (
            (Path(hf_home).expanduser() / "token",) if hf_home else ()
        ) + (Path.home() / ".cache" / "huggingface" / "token",)
        hf_tok = _resolve_token(hf_token, ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"), hf_files)
        if not hf_tok:
            raise RunCardError("Hugging Face run logging requires hf_token or HF_TOKEN.")
        rel_path = f"projects/{normalized['project_slug']}/runs/{filename}"
        branch_q = urllib.parse.quote(hf_branch, safe="")
        commit_url = f"https://huggingface.co/api/datasets/{hf_repo_id}/commit/{branch_q}"
        ndjson_lines = [
            json.dumps({"key": "header", "value": {"summary": f"handoff(run): log {normalized['project_slug']}/{filename}", "description": ""}}),
            json.dumps(
                {
                    "key": "file",
                    "value": {
                        "content": base64.b64encode(json_text.encode("utf-8")).decode("ascii"),
                        "path": rel_path,
                        "encoding": "base64",
                    },
                }
            ),
        ]
        hf_headers = {
            "Authorization": f"Bearer {hf_tok}",
            "Content-Type": "application/x-ndjson",
            "User-Agent": "google-ecosystem-colab-log-run",
        }
        status, _ = http_call("POST", commit_url, hf_headers, ("\n".join(ndjson_lines) + "\n").encode("utf-8"))
        if status >= 400:
            raise RunCardError(f"Hugging Face run upload failed for '{hf_repo_id}' (HTTP {status}).")
        hf_url = f"https://huggingface.co/datasets/{hf_repo_id}/blob/{hf_branch}/{rel_path}"

    if clean_bucket:
        client = gcs_client
        if client is None:
            if authenticate_colab:
                try:
                    from google.colab import auth as colab_auth  # type: ignore

                    colab_auth.authenticate_user()
                except ImportError:
                    pass
            from google.cloud import storage

            client = storage.Client()
        blob_path = f"{clean_prefix}/{normalized['project_slug']}/{filename}"
        client.bucket(clean_bucket).blob(blob_path).upload_from_string(
            json_text, content_type="application/json; charset=utf-8"
        )
        gcs_uri = f"gs://{clean_bucket}/{blob_path}"

    if clean_drive:
        base_drive = os.path.realpath(os.path.expanduser(clean_drive))
        proj_dir = os.path.realpath(os.path.join(base_drive, normalized["project_slug"]))
        if os.path.dirname(proj_dir) != base_drive:
            raise RunCardError("Project path escapes drive_dir.")
        dest_file = os.path.realpath(os.path.join(proj_dir, filename))
        if os.path.dirname(dest_file) != proj_dir:
            raise RunCardError("Run Card path escapes project folder.")
        _atomic_write_text(dest_file, json_text)
        drive_path = dest_file

    return {
        "filename": filename,
        "gcs_uri": gcs_uri,
        "drive_path": drive_path,
        "github_url": github_url,
        "hf_url": hf_url,
        "card": normalized,
    }
