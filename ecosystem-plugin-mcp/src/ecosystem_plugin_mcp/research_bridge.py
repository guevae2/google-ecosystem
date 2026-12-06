"""Phase M2 Track A async Deep Research client, ADC notebook staging, and Hub plan commit."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import secrets
from typing import Any

import httpx

from ecosystem_hub_mcp.git_backends import GitHubRepoBackend, HFDatasetBackend
from ecosystem_hub_mcp.linter import (
    MARKDOWN_LINK_TARGET_RE,
    MAX_BYTES,
    MODEL_RE,
    ensure_frontmatter,
    slugify_segment,
    validate_content,
)

from .state import (
    StateConflictError,
    StateValidationError,
    append_audit_jsonl,
    atomic_write_json,
    resolve_state_dir,
    utc_iso_now,
    utc_now,
    validate_slug,
)

DEFAULT_INTERACTIONS_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_DEEP_RESEARCH_AGENT = "deep-research-preview-04-2026"
NOTEBOOK_API_BASE_URL = "https://notebook.googleapis.com/v1"
NOTEBOOK_ADC_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)

ACTIVE_INTERACTION_STATUSES = frozenset({"queued", "in_progress", "requires_action", "requires_continuation"})
TERMINAL_INTERACTION_STATUSES = frozenset({"completed", "failed", "cancelled", "incomplete", "budget_exceeded", "timed_out"})
ADAPTIVE_POLL_BACKOFF_SECONDS = (5, 15, 30)
MAX_CONCURRENT_RESEARCH_JOBS = 1
MAX_RESEARCH_TIMEOUT_SECONDS = 900
INTERACTION_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{3,160}$")


class ResearchError(RuntimeError):
    """Raised when a Deep Research API or Notebook staging operation fails."""


def _sanitize_prose_for_hub(text: str) -> str:
    """Replace banned vendor/model tokens outside markdown links with neutral role terms."""
    out: list[str] = []
    pos = 0
    for match in MARKDOWN_LINK_TARGET_RE.finditer(text):
        out.append(MODEL_RE.sub("the planner", text[pos : match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(MODEL_RE.sub("the planner", text[pos:]))
    return "".join(out)


def _extract_report_text(payload: dict[str, Any]) -> str:
    """Extract synthesized Markdown text from an Interactions API payload (`steps` or `outputs`)."""
    chunks: list[str] = []
    steps = payload.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("type") not in {"model_output", "output", "final_response", None}:
                continue
            content = step.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                        chunks.append(block["text"])
            elif isinstance(content, str):
                chunks.append(content)
    if chunks:
        return "\n\n".join(c.strip() for c in chunks if c.strip()).strip()

    outputs = payload.get("outputs")
    if isinstance(outputs, list):
        for out in reversed(outputs):
            if isinstance(out, dict) and isinstance(out.get("text"), str) and out["text"].strip():
                return out["text"].strip()
    text = payload.get("text")
    return text.strip() if isinstance(text, str) else ""


def _next_poll_delay(poll_count: int) -> int:
    idx = min(max(int(poll_count), 0), len(ADAPTIVE_POLL_BACKOFF_SECONDS) - 1)
    return ADAPTIVE_POLL_BACKOFF_SECONDS[idx]


class ResearchJobStore:
    """Atomic 0600 store for async Deep Research jobs (`research-jobs.json`)."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "research-jobs.json"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "jobs": {}}
        try:
            import json

            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateValidationError(f"Corrupt research-jobs.json: {exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), dict):
            return {"version": 1, "jobs": {}}
        return {"version": 1, "jobs": raw["jobs"]}

    def save(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.path, {"version": 1, "jobs": data.get("jobs", {})})

    def list_jobs(self, *, project_slug: str = "") -> list[dict[str, Any]]:
        clean = validate_slug(project_slug) if project_slug else ""
        jobs = [
            j
            for j in self.load()["jobs"].values()
            if isinstance(j, dict) and (not clean or j.get("project_slug") == clean)
        ]
        jobs.sort(key=lambda j: str(j.get("created_at") or ""), reverse=True)
        return jobs

    def get(self, job_id: str) -> dict[str, Any] | None:
        val = self.load()["jobs"].get(str(job_id or "").strip())
        return dict(val) if isinstance(val, dict) else None

    def active_jobs(self) -> list[dict[str, Any]]:
        return [
            j
            for j in self.load()["jobs"].values()
            if isinstance(j, dict) and str(j.get("status") or "") in ACTIVE_INTERACTION_STATUSES
        ]

    def count_today(self, *, now: datetime | None = None) -> int:
        day_prefix = (now or utc_now()).strftime("%Y-%m-%d")
        return sum(
            1
            for j in self.load()["jobs"].values()
            if isinstance(j, dict) and str(j.get("created_at") or "").startswith(day_prefix)
        )

    def upsert(self, job: dict[str, Any]) -> dict[str, Any]:
        data = self.load()
        data["jobs"][str(job["job_id"])] = job
        self.save(data)
        return job


class DeepResearchClient:
    """Thin Interactions API client (`background=True`, adaptive poll, remote cancel)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_INTERACTIONS_BASE_URL,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise ResearchError("Missing API key in configured deep_research.credential_env.")
        self._api_key = clean_key
        self._base_url = base_url.rstrip("/")
        self._http = http_client
        self._timeout = float(timeout_seconds)

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }

    def _request(self, method: str, url: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._http is not None:
            resp = self._http.request(method, url, headers=self._headers(), json=json_body, timeout=self._timeout)
        else:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.request(method, url, headers=self._headers(), json=json_body)
        if resp.status_code >= 400:
            raise ResearchError(f"Interactions API {method} {url} failed with HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ResearchError(f"Interactions API returned non-JSON payload: {exc}") from exc
        if not isinstance(data, dict):
            raise ResearchError("Interactions API returned unexpected JSON structure.")
        return data

    def start_interaction(
        self,
        prompt: str,
        *,
        agent: str = DEFAULT_DEEP_RESEARCH_AGENT,
    ) -> dict[str, Any]:
        url = f"{self._base_url}/interactions"
        body = {
            "agent": agent,
            "input": prompt,
            "background": True,
        }
        return self._request("POST", url, json_body=body)

    def poll_interaction(self, interaction_id: str) -> dict[str, Any]:
        clean_id = _normalize_interaction_id(interaction_id)
        url = f"{self._base_url}/interactions/{clean_id}"
        return self._request("GET", url)

    def cancel_interaction(self, interaction_id: str) -> dict[str, Any]:
        clean_id = _normalize_interaction_id(interaction_id)
        url = f"{self._base_url}/interactions/{clean_id}/cancel"
        return self._request("POST", url, json_body={})


def _normalize_interaction_id(raw_id: str) -> str:
    clean = str(raw_id or "").strip()
    if clean.startswith("interactions/"):
        clean = clean.split("interactions/", 1)[1]
    if not INTERACTION_ID_RE.fullmatch(clean) or ".." in clean:
        raise ResearchError(f"Invalid interaction_id: '{raw_id}'.")
    return clean


def _resolve_adc_token() -> str:
    """Acquire an ADC bearer token strictly via google.auth.default() (zero IDE credential access)."""
    import google.auth
    from google.auth.transport.requests import Request as GoogleAuthRequest

    creds, _ = google.auth.default(scopes=list(NOTEBOOK_ADC_SCOPES))
    if not creds.valid or not creds.token:
        creds.refresh(GoogleAuthRequest())
    if not creds.token:
        raise ResearchError("Google ADC did not yield an access token.")
    return str(creds.token)


def stage_notebook_source_adc(
    *,
    notebook_id: str,
    display_name: str,
    markdown_text: str,
    gcp_project: str | None = None,
    http_client: httpx.Client | None = None,
    token_provider: Any = None,
) -> dict[str, Any]:
    """Deduplicate by case-insensitive displayName and upload a Markdown source via ADC."""
    clean_nb = str(notebook_id or "").strip()
    if not clean_nb:
        return {"staged": False, "reason": "no_notebook_id"}
    parent = clean_nb if clean_nb.startswith("notebooks/") else f"notebooks/{clean_nb}"
    if ".." in parent or not re.fullmatch(r"notebooks/[A-Za-z0-9._-]{3,128}", parent):
        raise StateValidationError(f"Invalid notebook_id '{notebook_id}'.")

    token = str(token_provider() if token_provider else _resolve_adc_token())
    headers: dict[str, str] = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    quota_proj = (gcp_project or os.environ.get("NOTEBOOK_GCP_PROJECT", "")).strip()
    if quota_proj:
        headers["x-goog-user-project"] = quota_proj

    list_url = f"{NOTEBOOK_API_BASE_URL}/{parent}/sources"
    if http_client is not None:
        list_resp = http_client.get(list_url, headers=headers, timeout=20.0)
    else:
        with httpx.Client(timeout=20.0) as client:
            list_resp = client.get(list_url, headers=headers)
    if list_resp.status_code >= 400:
        raise ResearchError(f"Notebook list_sources failed with HTTP {list_resp.status_code}: {list_resp.text[:240]}")
    existing = list_resp.json().get("sources", []) if isinstance(list_resp.json(), dict) else []
    target_cf = display_name.strip().casefold()
    for src in existing:
        if isinstance(src, dict) and str(src.get("displayName") or "").strip().casefold() == target_cf:
            return {
                "staged": True,
                "deduplicated": True,
                "source_name": src.get("name"),
                "display_name": display_name,
            }

    payload = {
        "displayName": display_name,
        "mimeType": "text/markdown",
        "textContent": {"content": markdown_text},
    }
    if http_client is not None:
        create_resp = http_client.post(list_url, headers=headers, json=payload, timeout=30.0)
    else:
        with httpx.Client(timeout=30.0) as client:
            create_resp = client.post(list_url, headers=headers, json=payload)
    if create_resp.status_code >= 400:
        raise ResearchError(
            f"Notebook create_source failed with HTTP {create_resp.status_code}: {create_resp.text[:240]}"
        )
    created = create_resp.json() if isinstance(create_resp.json(), dict) else {}
    return {
        "staged": True,
        "deduplicated": False,
        "source_name": created.get("name"),
        "display_name": display_name,
    }


def build_clean_inbox_plan(
    *,
    project_name: str,
    project_slug: str,
    goal: str,
    report_markdown: str,
    execution_id: str,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Wrap synthesized research into a lint-clean approved Hub inbox Markdown plan."""
    ts = now or utc_now()
    slug = validate_slug(project_slug)
    title_slug = slugify_segment(goal[:48] or "deep-research-plan", field_name="title")
    filename = f"{title_slug}-{ts.strftime('%Y%m%d-%H%M')}.md"
    clean_goal = _sanitize_prose_for_hub(" ".join(goal.split()))
    clean_report = _sanitize_prose_for_hub(report_markdown.strip())

    # Truncate gracefully if raw report approaches 200 KiB Hub cap.
    max_body_chars = MAX_BYTES - 4096
    if len(clean_report.encode("utf-8")) > max_body_chars:
        clean_report = clean_report.encode("utf-8")[:max_body_chars].decode("utf-8", errors="ignore") + "\n\n*(truncated to stay within 200 KiB Hub limit)*"

    clean_proj = _sanitize_prose_for_hub(project_name)
    raw_md = (
        "---\n"
        f"project: {clean_proj}\n"
        f"project_slug: {slug}\n"
        f"title: {clean_goal[:80]}\n"
        "status: approved\n"
        f"updated: {ts.isoformat()}\n"
        "source: track-a-research\n"
        f"x_ecosystem_execution_id: {execution_id}\n"
        "---\n\n"
        f"# {clean_proj}: {clean_goal}\n\n"
        "## Goal\n"
        f"{clean_goal}\n\n"
        "## Constraints / Risks\n"
        "- Generated via Track A async research; verify invariants and test gates before merging.\n"
        "- Never push directly to `main`, never commit secrets, and preserve existing test suites.\n\n"
        "## Ordered Steps\n"
        "1. Review the synthesized research findings below against repository `AGENTS.md`.\n"
        "2. Implement changes inside an isolated branch/worktree with full unit test coverage.\n"
        "3. Run the verification gate and open a Draft PR for review.\n\n"
        "## Synthesized Research Findings\n\n"
        f"{clean_report}\n\n"
        "## Verification Gate\n"
        "- All repository unit & integration tests pass.\n"
        "- Secret, PII, and lint checks pass with 0 errors.\n"
    )
    normalized = ensure_frontmatter(
        raw_md,
        status="approved",
        source="track-a-research",
        now=ts,
    )
    validate_content(normalized)
    return filename, normalized


def _commit_plan_to_hub(
    *,
    project_entry: dict[str, Any],
    project_slug: str,
    filename: str,
    content: str,
    backend_factory: Any = None,
) -> dict[str, Any]:
    mode = str(project_entry.get("handoff_mode") or "").strip()
    hub_repo = str(project_entry.get("hub_repo") or "").strip()
    rel_key = f"projects/{project_slug}/inbox/{filename}"

    if backend_factory is not None:
        backend = backend_factory(mode, hub_repo)
        backend.write_text(rel_key, content)
        return {"committed": True, "target": f"{hub_repo}/{rel_key}" if hub_repo else rel_key}

    if mode == "1A-github" and hub_repo:
        backend = GitHubRepoBackend(hub_repo)
        backend.write_text(rel_key, content)
        return {"committed": True, "target": f"{hub_repo}/{rel_key}"}
    if mode == "1A-hf" and hub_repo:
        backend = HFDatasetBackend(hub_repo)
        backend.write_text(rel_key, content)
        return {"committed": True, "target": f"{hub_repo}/{rel_key}"}
    return {"committed": False, "reason": f"unsupported_handoff_mode:{mode or 'none'}"}


def start_research_job(
    *,
    state_dir: Path,
    canonical_projects: dict[str, dict[str, Any]],
    deep_research_cfg: dict[str, Any],
    project_slug: str,
    goal: str,
    client: DeepResearchClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Start one background Track A Deep Research job with concurrency & daily cap enforcement."""
    ts = now or utc_now()
    slug = validate_slug(project_slug)
    entry = canonical_projects.get(slug)
    if entry is None:
        raise StateValidationError(f"Project '{slug}' is not registered in projects.json.")
    clean_goal = " ".join(str(goal or "").split())
    if not clean_goal:
        raise StateValidationError("Research goal must not be empty.")

    store = ResearchJobStore(state_dir)
    if len(store.active_jobs()) >= MAX_CONCURRENT_RESEARCH_JOBS:
        raise StateConflictError(
            "A Deep Research job is already active (max_concurrent_jobs = 1). Wait for it to finish or cancel it first."
        )
    daily_cap = max(1, int(deep_research_cfg.get("daily_job_cap") or 5))
    if store.count_today(now=ts) >= daily_cap:
        raise StateConflictError(f"Daily Deep Research job cap ({daily_cap}) reached for today.")

    timeout_seconds = min(max(60, int(deep_research_cfg.get("timeout_seconds") or 900)), MAX_RESEARCH_TIMEOUT_SECONDS)
    cred_env = str(deep_research_cfg.get("credential_env") or "ECOSYSTEM_RESEARCH_KEY").strip()
    if client is None:
        api_key = os.environ.get(cred_env, "").strip()
        if not api_key:
            raise ResearchError(
                f"Environment variable '{cred_env}' is not set; export your API key before launching Track A research."
            )
        client = DeepResearchClient(api_key=api_key)

    project_name = str(entry.get("project") or slug)
    prompt = (
        f"Research and produce an engineering design report for project '{project_name}' ({slug}).\n"
        f"Goal: {clean_goal}\n"
        "Provide verified architecture patterns, concrete failure modes, edge cases, ordered steps, and verification checks."
    )
    resp = client.start_interaction(prompt)
    raw_id = str(resp.get("id") or resp.get("name") or "").strip()
    if not raw_id:
        raise ResearchError("Interactions API did not return an interaction id.")
    interaction_id = _normalize_interaction_id(raw_id)
    job_id = f"res-{slug[:18]}-{secrets.token_hex(4)}"
    execution_id = f"exec-{secrets.token_hex(6)}"

    job = {
        "job_id": job_id,
        "execution_id": execution_id,
        "interaction_id": interaction_id,
        "project_slug": slug,
        "project": project_name,
        "goal": clean_goal[:500],
        "agent": DEFAULT_DEEP_RESEARCH_AGENT,
        "status": str(resp.get("status") or "queued"),
        "created_at": ts.isoformat(),
        "updated_at": ts.isoformat(),
        "timeout_at": (ts + timedelta(seconds=timeout_seconds)).isoformat(),
        "poll_count": 0,
        "next_poll_seconds": _next_poll_delay(0),
        "last_event_id": resp.get("last_event_id"),
        "log_job_id": job_id,
        "notebook_result": None,
        "inbox_result": None,
        "error": None,
    }
    store.upsert(job)
    append_audit_jsonl(
        state_dir,
        {
            "action": "research:start",
            "job_id": job_id,
            "project_slug": slug,
            "interaction_id": interaction_id,
        },
    )
    return job


def poll_research_job(
    *,
    state_dir: Path,
    canonical_projects: dict[str, dict[str, Any]],
    deep_research_cfg: dict[str, Any],
    job_id: str,
    client: DeepResearchClient | None = None,
    notebook_http_client: httpx.Client | None = None,
    notebook_token_provider: Any = None,
    hub_backend_factory: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Poll an active Deep Research job; cancel remotely on timeout, stage & commit on completion."""
    ts = now or utc_now()
    store = ResearchJobStore(state_dir)
    job = store.get(job_id)
    if job is None:
        raise StateValidationError(f"Unknown research job_id '{job_id}'.")

    if str(job.get("status") or "") in TERMINAL_INTERACTION_STATUSES:
        return job

    cred_env = str(deep_research_cfg.get("credential_env") or "ECOSYSTEM_RESEARCH_KEY").strip()
    if client is None:
        api_key = os.environ.get(cred_env, "").strip()
        if not api_key:
            raise ResearchError(f"Environment variable '{cred_env}' is not set.")
        client = DeepResearchClient(api_key=api_key)

    timeout_dt = datetime.fromisoformat(str(job["timeout_at"]))
    if ts >= timeout_dt:
        cancel_err = None
        try:
            client.cancel_interaction(str(job["interaction_id"]))
        except Exception as exc:
            cancel_err = str(exc)
        job["status"] = "timed_out"
        job["updated_at"] = ts.isoformat()
        job["error"] = (
            f"Exceeded hard client timeout ({job['timeout_at']}); remote cancel requested"
            + (f" (cancel warning: {cancel_err})" if cancel_err else ".")
        )
        store.upsert(job)
        append_audit_jsonl(state_dir, {"action": "research:timeout", "job_id": job_id, "error": job["error"]})
        return job

    resp = client.poll_interaction(str(job["interaction_id"]))
    status = str(resp.get("status") or "in_progress")
    job["status"] = status
    job["poll_count"] = int(job.get("poll_count") or 0) + 1
    job["next_poll_seconds"] = _next_poll_delay(job["poll_count"])
    if resp.get("last_event_id") is not None:
        job["last_event_id"] = resp.get("last_event_id")
    job["updated_at"] = ts.isoformat()

    if status == "completed":
        report_text = _extract_report_text(resp) or "(empty research output)"
        logs_dir = Path(state_dir) / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = logs_dir / f"{job['job_id']}.log"
        log_path.write_text(report_text + "\n", encoding="utf-8")
        if os.name == "posix":
            os.chmod(log_path, 0o600)

        slug = str(job["project_slug"])
        entry = canonical_projects.get(slug, {})

        if deep_research_cfg.get("auto_stage_notebook", True) and entry.get("notebook_id"):
            display_name = f"Track A Research - {job['job_id']}"
            try:
                job["notebook_result"] = stage_notebook_source_adc(
                    notebook_id=str(entry["notebook_id"]),
                    display_name=display_name,
                    markdown_text=report_text,
                    gcp_project=entry.get("gcp_project_id"),
                    http_client=notebook_http_client,
                    token_provider=notebook_token_provider,
                )
            except Exception as exc:
                job["notebook_result"] = {"staged": False, "error": str(exc)[:300]}

        if deep_research_cfg.get("auto_commit_approved_plan", True) and entry:
            try:
                filename, plan_md = build_clean_inbox_plan(
                    project_name=str(entry.get("project") or slug),
                    project_slug=slug,
                    goal=str(job.get("goal") or "Deep research plan"),
                    report_markdown=report_text,
                    execution_id=str(job.get("execution_id") or job["job_id"]),
                    now=ts,
                )
                job["inbox_result"] = _commit_plan_to_hub(
                    project_entry=entry,
                    project_slug=slug,
                    filename=filename,
                    content=plan_md,
                    backend_factory=hub_backend_factory,
                )
            except Exception as exc:
                job["inbox_result"] = {"committed": False, "error": str(exc)[:300]}
    elif status in {"failed", "cancelled", "incomplete", "budget_exceeded"}:
        job["error"] = str(resp.get("error") or f"Research interaction ended with status '{status}'.")

    store.upsert(job)
    append_audit_jsonl(
        state_dir,
        {
            "action": "research:poll",
            "job_id": job_id,
            "status": status,
            "poll_count": job["poll_count"],
        },
    )
    return job


def cancel_research_job(
    *,
    state_dir: Path,
    deep_research_cfg: dict[str, Any],
    job_id: str,
    client: DeepResearchClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Cancel an active Deep Research interaction remotely and persist cancelled state."""
    ts = now or utc_now()
    store = ResearchJobStore(state_dir)
    job = store.get(job_id)
    if job is None:
        raise StateValidationError(f"Unknown research job_id '{job_id}'.")
    if str(job.get("status") or "") in TERMINAL_INTERACTION_STATUSES:
        return job

    cred_env = str(deep_research_cfg.get("credential_env") or "ECOSYSTEM_RESEARCH_KEY").strip()
    if client is None:
        api_key = os.environ.get(cred_env, "").strip()
        if not api_key:
            raise ResearchError(f"Environment variable '{cred_env}' is not set.")
        client = DeepResearchClient(api_key=api_key)

    client.cancel_interaction(str(job["interaction_id"]))
    job["status"] = "cancelled"
    job["updated_at"] = ts.isoformat()
    store.upsert(job)
    append_audit_jsonl(state_dir, {"action": "research:cancel", "job_id": job_id})
    return job
