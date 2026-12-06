"""Tests for v2.1 Cross-Project Memory (gemini-embedding-2) + Decision Router (gemini-decision-1) + Dual Track B Prompts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from ecosystem_plugin_mcp.mcp_server import create_server
from ecosystem_plugin_mcp.memory_router import (
    GeminiDecisionClient,
    GeminiEmbeddingClient,
    MAX_NOTEBOOK_PROMPT_CHARS,
    MemoryIndexStore,
    build_smart_track_b_prompts,
)
from ecosystem_plugin_mcp.state import PluginConfigStore, StateValidationError


def _run(coro):
    return asyncio.run(coro)


def _setup_two_projects(tmp_path: Path) -> tuple[Path, dict]:
    vault = tmp_path / "Vault"
    (vault / "_Handoff" / "old").mkdir(parents=True)
    (vault / "Alpha App").mkdir(parents=True)
    (vault / "Beta Service").mkdir(parents=True)

    # Safe past lesson in Alpha
    (vault / "Alpha App" / "ALP lesson - cloud run healthz.md").write_text(
        "# Lesson: Cloud Run healthz\n\nAlways expose GET /health because GFE reserves /healthz.\n",
        encoding="utf-8",
    )
    # Archived plan in Beta
    (vault / "_Handoff" / "old" / "BET plan - oauth-cache.md").write_text(
        "---\ntitle: OAuth token cache\nstatus: implemented\n---\n\nPersist OAuth DCR clients in GCS _oauth/.\n",
        encoding="utf-8",
    )
    # Secret-bearing file MUST be skipped by MemoryIndexStore
    bad_tok = "sk-" + "ShouldNeverBeIndexed123456789"
    (vault / "Alpha App" / "ALP leak.md").write_text(
        f"# Secret note\nAPI_KEY={bad_tok}\n",
        encoding="utf-8",
    )
    # Symlink MUST be skipped
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside secret file\n", encoding="utf-8")
    (vault / "Alpha App" / "ALP symlink.md").symlink_to(outside)

    repo_a = tmp_path / "alpha"
    repo_b = tmp_path / "beta"
    repo_a.mkdir()
    repo_b.mkdir()

    canonical = {
        "alpha": {
            "project": "Alpha App",
            "tag": "ALP",
            "repo": str(repo_a),
            "obsidian_enabled": True,
            "vault": str(vault),
            "folder": "Alpha App",
            "handoff_mode": "1A-github",
            "hub_repo": "owner/hub",
            "notebook_id": "nb-alpha",
        },
        "beta": {
            "project": "Beta Service",
            "tag": "BET",
            "repo": str(repo_b),
            "obsidian_enabled": True,
            "vault": str(vault),
            "folder": "Beta Service",
            "handoff_mode": "1A-github",
            "hub_repo": "owner/hub",
            "notebook_id": "nb-beta",
        },
    }
    reg_path = tmp_path / "projects.json"
    reg_path.write_text(json.dumps({"version": 1, "projects": canonical}), encoding="utf-8")
    return reg_path, canonical


def test_embedding_client_respects_gemini_embedding_2_no_task_type_rule() -> None:
    seen_bodies: list[dict] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        seen_bodies.append({"url": str(req.url), "body": body, "headers": dict(req.headers)})
        return httpx.Response(200, json={"embedding": {"values": [3.0, 4.0]}})

    http = httpx.Client(transport=httpx.MockTransport(_handler))

    # gemini-embedding-2 MUST NOT send taskType and MUST send outputDimensionality
    c2 = GeminiEmbeddingClient(
        provider="gemini",
        model="gemini-embedding-2",
        output_dimensionality=768,
        api_key="test-key",
        http_client=http,
    )
    vec2 = c2.embed_text("healthz trap", is_query=True)
    assert vec2 == [0.6, 0.8]
    assert seen_bodies[0]["url"].endswith("/models/gemini-embedding-2:embedContent")
    assert "taskType" not in seen_bodies[0]["body"]
    assert seen_bodies[0]["body"]["outputDimensionality"] == 768

    # Legacy gemini-embedding-001 sends taskType
    c1 = GeminiEmbeddingClient(
        provider="gemini",
        model="gemini-embedding-001",
        output_dimensionality=768,
        api_key="test-key",
        http_client=http,
    )
    c1.embed_text("healthz trap", is_query=True)
    assert seen_bodies[1]["body"]["taskType"] == "RETRIEVAL_QUERY"


def test_memory_index_skips_secrets_symlinks_and_caches_vectors(tmp_path: Path) -> None:
    _, canonical = _setup_two_projects(tmp_path)
    embed_calls = {"n": 0}

    def _emb_handler(req: httpx.Request) -> httpx.Response:
        embed_calls["n"] += 1
        body = json.loads(req.content.decode("utf-8"))
        txt = body["content"]["parts"][0]["text"].lower()
        vec = [1.0, 0.0] if "healthz" in txt else [0.0, 1.0]
        return httpx.Response(200, json={"embedding": {"values": vec}})

    emb_client = GeminiEmbeddingClient(
        provider="gemini",
        model="gemini-embedding-2",
        output_dimensionality=768,
        api_key="k",
        http_client=httpx.Client(transport=httpx.MockTransport(_emb_handler)),
    )
    store = MemoryIndexStore(tmp_path / "state")
    mr_cfg = {
        "mode": "decision_and_embedding",
        "embedding_provider": "gemini",
        "embedding_model": "gemini-embedding-2",
        "embedding_dim": 768,
    }

    r1 = store.reindex(canonical, mr_cfg, embedding_client=emb_client)
    assert r1["indexed_docs"] == 2  # leak.md & symlink.md both skipped!
    assert r1["embedded_new"] == 2
    assert r1["reused_vectors"] == 0
    assert embed_calls["n"] == 2

    # Second reindex with unchanged files MUST reuse 100% of cached vectors (0 new API calls)
    r2 = store.reindex(canonical, mr_cfg, embedding_client=emb_client)
    assert r2["embedded_new"] == 0
    assert r2["reused_vectors"] == 2
    assert embed_calls["n"] == 2

    # Cosine search finds the healthz lesson first
    hits, used_emb = store.search("Fix Cloud Run healthz 404 probe", canonical, mr_cfg, embedding_client=emb_client)
    assert used_emb is True
    assert hits and hits[0]["project_slug"] == "alpha"
    assert "healthz" in hits[0]["title"].lower()


def test_decision_router_and_dual_track_b_prompts_under_900_chars(tmp_path: Path) -> None:
    _, canonical = _setup_two_projects(tmp_path)
    seen_decision_req: list[dict] = []

    def _dec_handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content.decode("utf-8"))
        seen_decision_req.append(payload)
        return httpx.Response(
            200,
            json={
                "answers": {
                    "project": {"type": "choice", "choice": "beta", "confidence": 0.94},
                    "is_duplicate": {"type": "noul", "noul": 0.82, "confidence": 0.88},
                    "needs_research": {"type": "noul", "noul": 0.78, "confidence": 0.85},
                    "risk_score": {"type": "score", "score": 3.4, "confidence": 0.90},
                },
                "usage": {"total_input_tokens": 110, "total_output_tokens": 0},
            },
        )

    dec_client = GeminiDecisionClient(
        api_key="k",
        model="gemini-decision-1",
        http_client=httpx.Client(transport=httpx.MockTransport(_dec_handler)),
    )

    long_goal = "Persist OAuth DCR token cache cleanly across cold starts " + ("detail " * 200)
    out = build_smart_track_b_prompts(
        state_dir=tmp_path / "state",
        canonical_projects=canonical,
        memory_cfg={"mode": "decision_and_embedding", "decision_model": "gemini-decision-1"},
        project_slug="",  # auto-routed by gemini-decision-1!
        goal=long_goal,
        decision_client=dec_client,
    )

    assert out["project_slug"] == "beta"
    assert out["decision"]["used_decision_model"] is True
    assert out["decision"]["is_duplicate"] is True
    assert out["decision"]["risk_score"] == 4
    assert out["decision"]["recommended_route"] == "review_existing_plan"
    assert len(out["notebook_search_prompt"]) <= MAX_NOTEBOOK_PROMPT_CHARS
    assert "Using ecosystem-planner for Beta Service" in out["prompt"]
    assert "security invariants" in out["prompt"]

    # Verify exact /v1beta/decisions wire schema (`choice` uses dict criteria, `score` uses list criteria)
    q = seen_decision_req[0]["questions"]
    assert q["project"]["type"] == "choice" and isinstance(q["project"]["criteria"], dict)
    assert q["risk_score"]["type"] == "score" and isinstance(q["risk_score"]["criteria"], list)
    assert q["needs_research"]["type"] == "noul" and "instructions" in q["needs_research"]


def test_mcp_server_memory_router_config_reindex_and_8_tool_lock(tmp_path: Path) -> None:
    reg_path, _ = _setup_two_projects(tmp_path)
    state_dir = tmp_path / "state"

    server = create_server(
        registry_path=str(reg_path),
        state_dir=state_dir,
        plugin_data_dir=tmp_path / "plugin-data",
    )
    tools = _run(server.list_tools())
    assert len(tools) == 8  # Exact 8-tool surface preserved!

    # Reject raw API key in configure_memory_router
    with pytest.raises(Exception, match="credential_env"):
        _run(
            server.call_tool(
                "app_preview_mutation",
                {
                    "action": "configure_memory_router",
                    "payload": {
                        "mode": "decision_and_embedding",
                        "credential_env": "AIza" + "FakeRawGoogleKey123456789012345",
                    },
                },
            )
        )

    # Valid configure_memory_router + reindex_memory CAS round-trip
    prev = _run(
        server.call_tool(
            "app_preview_mutation",
            {
                "action": "configure_memory_router",
                "payload": {
                    "mode": "decision_and_embedding",
                    "embedding_provider": "gemini",
                    "embedding_model": "gemini-embedding-2",
                    "embedding_dim": 768,
                    "decision_model": "gemini-decision-1",
                    "credential_env": "GEMINI_API_KEY",
                },
            },
        )
    ).structured_content
    conf = _run(
        server.call_tool("app_confirm_mutation", {"approval_id": prev["approval_id"]})
    ).structured_content
    assert conf["memory_router"]["mode"] == "decision_and_embedding"
    assert conf["memory_router"]["embedding_model"] == "gemini-embedding-2"
    assert conf["memory_router"]["decision_model"] == "gemini-decision-1"

    idx_prev = _run(
        server.call_tool("app_preview_mutation", {"action": "reindex_memory", "payload": {}})
    ).structured_content
    idx_conf = _run(
        server.call_tool("app_confirm_mutation", {"approval_id": idx_prev["approval_id"]})
    ).structured_content
    assert idx_conf["reindex"]["indexed_docs"] == 2

    # Dual Track B prompt tool works cleanly (even without key set -> safe 0-token fallback)
    detour = _run(
        server.call_tool(
            "app_generate_detour_prompt",
            {"project_slug": "", "goal": "Fix Cloud Run healthz 404"},
        )
    ).structured_content
    assert detour["project_slug"] == "alpha"
    assert detour["notebook_search_prompt"] and len(detour["notebook_search_prompt"]) <= MAX_NOTEBOOK_PROMPT_CHARS
    assert "Using ecosystem-planner for Alpha App" in detour["prompt"]
    assert detour["memory_hits"] and detour["memory_hits"][0]["project_slug"] == "alpha"


def test_memory_router_blocks_secret_goals_traversal_and_supports_openai_embeddings(tmp_path: Path) -> None:
    _, canonical = _setup_two_projects(tmp_path)
    called = {"http": 0}

    def _never_called(_req: httpx.Request) -> httpx.Response:
        called["http"] += 1
        return httpx.Response(500)

    bad_secret = "sk-" + "LiveSecretInGoal1234567890"
    with pytest.raises(StateValidationError, match="secret-like"):
        build_smart_track_b_prompts(
            state_dir=tmp_path / "state",
            canonical_projects=canonical,
            memory_cfg={"mode": "decision_and_embedding"},
            goal=f"Rotate key {bad_secret} on prod",
            embedding_client=GeminiEmbeddingClient(
                api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(_never_called))
            ),
            decision_client=GeminiDecisionClient(
                api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(_never_called))
            ),
        )
    assert called["http"] == 0

    # Vault folder traversal via "../outside-dir" MUST be skipped
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "secret_note.md").write_text("# Escaped\nDo not index.\n", encoding="utf-8")
    tampered = dict(canonical)
    tampered["alpha"] = {**canonical["alpha"], "folder": "../outside-dir"}
    idx = MemoryIndexStore(tmp_path / "state-trav").reindex(tampered, {"mode": "off"})
    indexed_names = [d["filename"] for d in MemoryIndexStore(tmp_path / "state-trav").load()["docs"]]
    assert "secret_note.md" not in indexed_names

    # OpenAI-compatible local embeddings (Ollama / llama.cpp) normalize cleanly
    def _oai_handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url).endswith("/embeddings")
        return httpx.Response(200, json={"data": [{"embedding": [6.0, 8.0]}]})

    oai_client = GeminiEmbeddingClient(
        provider="openai_compatible",
        model="nomic-embed-text",
        output_dimensionality=768,
        openai_endpoint="http://127.0.0.1:11434/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(_oai_handler)),
    )
    assert oai_client.embed_text("local memory test") == [0.6, 0.8]

