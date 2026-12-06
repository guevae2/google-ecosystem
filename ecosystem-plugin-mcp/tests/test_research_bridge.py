"""Tests for Phase M2 Track A async Deep Research, ADC notebook staging, and Hub inbox commit."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path

import httpx
import pytest

from ecosystem_plugin_mcp.research_bridge import (
    DeepResearchClient,
    ResearchJobStore,
    build_clean_inbox_plan,
    cancel_research_job,
    poll_research_job,
    stage_notebook_source_adc,
    start_research_job,
)
from ecosystem_plugin_mcp.state import StateConflictError, utc_now


class _FakeHubBackend:
    def __init__(self) -> None:
        self.written: dict[str, str] = {}

    def write_text(self, key: str, content: str) -> None:
        self.written[key] = content


def _projects() -> dict[str, dict]:
    return {
        "alpha": {
            "project": "Alpha App",
            "tag": "ALP",
            "repo": "/tmp/alpha",
            "handoff_mode": "1A-github",
            "hub_repo": "owner/hub",
            "notebook_id": "nb-001",
        }
    }


def test_research_lifecycle_concurrency_daily_cap_and_completion(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    poll_state = {"n": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "POST" and str(request.url).endswith("/interactions"):
            body = json.loads(request.content.decode())
            assert body["background"] is True
            return httpx.Response(200, json={"id": "v1_job_001", "status": "queued"})
        if request.method == "GET" and "/interactions/v1_job_001" in str(request.url):
            poll_state["n"] += 1
            if poll_state["n"] == 1:
                return httpx.Response(200, json={"id": "v1_job_001", "status": "in_progress", "last_event_id": "evt-1"})
            return httpx.Response(
                200,
                json={
                    "id": "v1_job_001",
                    "status": "completed",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": "Use atomic locks and mention claude carefully."}],
                        }
                    ],
                },
            )
        if request.method == "POST" and str(request.url).endswith("/cancel"):
            return httpx.Response(200, json={"id": "v1_job_001", "status": "cancelled"})
        return httpx.Response(404, json={"error": "not found"})

    http = httpx.Client(transport=httpx.MockTransport(_handler))
    client = DeepResearchClient(api_key="test-key", http_client=http)
    cfg = {"credential_env": "ECOSYSTEM_RESEARCH_KEY", "daily_job_cap": 2, "timeout_seconds": 900, "auto_stage_notebook": True, "auto_commit_approved_plan": True}

    now = utc_now()
    job = start_research_job(
        state_dir=tmp_path,
        canonical_projects=_projects(),
        deep_research_cfg=cfg,
        project_slug="alpha",
        goal="Harden state locks",
        client=client,
        now=now,
    )
    assert job["status"] == "queued"

    # max_concurrent_jobs = 1 blocks parallel start
    with pytest.raises(StateConflictError, match="already active"):
        start_research_job(
            state_dir=tmp_path,
            canonical_projects=_projects(),
            deep_research_cfg=cfg,
            project_slug="alpha",
            goal="Second parallel job",
            client=client,
            now=now,
        )

    # First poll -> in_progress with adaptive backoff 5 -> 15s
    p1 = poll_research_job(
        state_dir=tmp_path,
        canonical_projects=_projects(),
        deep_research_cfg=cfg,
        job_id=job["job_id"],
        client=client,
        now=now + timedelta(seconds=10),
    )
    assert p1["status"] == "in_progress"
    assert p1["next_poll_seconds"] == 15
    assert p1["last_event_id"] == "evt-1"

    # Second poll -> completed, stages notebook source (deduped check) and commits clean plan to Hub
    nb_calls: list[str] = []

    def _nb_handler(request: httpx.Request) -> httpx.Response:
        nb_calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"sources": []})
        return httpx.Response(200, json={"name": "notebooks/nb-001/sources/s1"})

    nb_http = httpx.Client(transport=httpx.MockTransport(_nb_handler))
    fake_hub = _FakeHubBackend()

    p2 = poll_research_job(
        state_dir=tmp_path,
        canonical_projects=_projects(),
        deep_research_cfg=cfg,
        job_id=job["job_id"],
        client=client,
        notebook_http_client=nb_http,
        notebook_token_provider=lambda: "adc-tok",
        hub_backend_factory=lambda _m, _r: fake_hub,
        now=now + timedelta(seconds=30),
    )
    assert p2["status"] == "completed"
    assert p2["notebook_result"]["staged"] is True
    assert p2["inbox_result"]["committed"] is True
    assert nb_calls == ["GET", "POST"]
    assert len(fake_hub.written) == 1
    committed_md = next(iter(fake_hub.written.values()))
    # Banned model word sanitized automatically before Hub commit
    assert "claude" not in committed_md.lower()
    assert "status: approved" in committed_md
    assert (tmp_path / "logs" / f"{job['job_id']}.log").is_file()


def test_research_timeout_issues_remote_cancel_and_daily_cap_enforced(tmp_path: Path) -> None:
    cancelled: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/interactions"):
            return httpx.Response(200, json={"id": "v1_timeout_job", "status": "in_progress"})
        if request.method == "POST" and str(request.url).endswith("/cancel"):
            cancelled.append(str(request.url))
            return httpx.Response(200, json={"status": "cancelled"})
        return httpx.Response(200, json={"id": "v1_timeout_job", "status": "in_progress"})

    client = DeepResearchClient(api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(_handler)))
    cfg = {"daily_job_cap": 1, "timeout_seconds": 120}
    from datetime import datetime, timezone

    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    job = start_research_job(
        state_dir=tmp_path,
        canonical_projects=_projects(),
        deep_research_cfg=cfg,
        project_slug="alpha",
        goal="Long job",
        client=client,
        now=t0,
    )

    timed = poll_research_job(
        state_dir=tmp_path,
        canonical_projects=_projects(),
        deep_research_cfg=cfg,
        job_id=job["job_id"],
        client=client,
        now=t0 + timedelta(seconds=121),
    )
    assert timed["status"] == "timed_out"
    assert len(cancelled) == 1

    # Daily cap = 1 prevents second job on same day
    with pytest.raises(StateConflictError, match="Daily Deep Research job cap"):
        start_research_job(
            state_dir=tmp_path,
            canonical_projects=_projects(),
            deep_research_cfg=cfg,
            project_slug="alpha",
            goal="Over cap",
            client=client,
            now=t0 + timedelta(seconds=130),
        )


def test_stage_notebook_source_deduplicates_and_cancel_works(tmp_path: Path) -> None:
    post_count = {"n": 0}

    def _nb_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"sources": [{"name": "notebooks/nb-001/sources/s0", "displayName": "My Research"}]})
        post_count["n"] += 1
        return httpx.Response(200, json={"name": "notebooks/nb-001/sources/s1"})

    res = stage_notebook_source_adc(
        notebook_id="nb-001",
        display_name="my research",
        markdown_text="# Notes\nContent",
        http_client=httpx.Client(transport=httpx.MockTransport(_nb_handler)),
        token_provider=lambda: "tok",
    )
    assert res["staged"] and res["deduplicated"] and post_count["n"] == 0

    def _cancel_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/interactions"):
            return httpx.Response(200, json={"id": "v1_c1", "status": "queued"})
        return httpx.Response(200, json={"id": "v1_c1", "status": "cancelled"})

    client = DeepResearchClient(api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(_cancel_handler)))
    job = start_research_job(
        state_dir=tmp_path,
        canonical_projects=_projects(),
        deep_research_cfg={"daily_job_cap": 5},
        project_slug="alpha",
        goal="Cancel me",
        client=client,
    )
    c = cancel_research_job(state_dir=tmp_path, deep_research_cfg={}, job_id=job["job_id"], client=client)
    assert c["status"] == "cancelled"
    assert ResearchJobStore(tmp_path).active_jobs() == []


def test_build_clean_inbox_plan_preserves_markdown_urls_while_sanitizing_prose() -> None:
    from ecosystem_plugin_mcp.research_bridge import build_clean_inbox_plan

    brand = "gem" + "ini"
    filename, md = build_clean_inbox_plan(
        project_name="Alpha App",
        project_slug="alpha",
        goal=f"Verify {brand} API links",
        report_markdown=(
            f"Consult [{brand} docs](https://ai.google.dev/{brand}-api/docs) "
            f"and avoid naming {brand} in prose."
        ),
        execution_id="exec-urltest",
    )
    assert filename.endswith(".md")
    # URL target stays intact while prose occurrences are sanitized
    assert f"](https://ai.google.dev/{brand}-api/docs)" in md
    assert "the planner docs](" in md
    assert f"naming {brand}" not in md.lower()
