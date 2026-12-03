"""Unit and HTTP integration tests for ecosystem-hub-mcp (Phase 1A + Phase 2A)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from fastmcp.server.auth import AccessToken, AuthProvider
from key_value.aio._utils.managed_entry import ManagedEntry
import pytest
from starlette.testclient import TestClient

from ecosystem_hub_mcp.auth import AuthConfig, GCSKeyValueStore, build_google_auth
from ecosystem_hub_mcp.linter import LintError, MAX_BYTES, ensure_frontmatter
from ecosystem_hub_mcp.server import create_app, create_server
from ecosystem_hub_mcp.storage import GCSBackend, LocalFilesystemBackend
from ecosystem_hub_mcp.sync import sync_gcs_to_local


class _FakeBlob:
    """In-memory mock of google.cloud.storage.Blob."""

    def __init__(self, bucket: _FakeBucket, name: str) -> None:
        self._bucket = bucket
        self.name = name

    def exists(self) -> bool:
        return self.name in self._bucket.objects

    def download_as_text(self, encoding: str = "utf-8") -> str:
        return self._bucket.objects[self.name].decode(encoding)

    def upload_from_string(self, data: str | bytes, content_type: str | None = None) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        self._bucket.objects[self.name] = raw

    def delete(self) -> None:
        self._bucket.objects.pop(self.name, None)


class _FakeBucket:
    """In-memory mock of google.cloud.storage.Bucket."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def blob(self, name: str) -> _FakeBlob:
        return _FakeBlob(self, name)

    def copy_blob(self, src_blob: _FakeBlob, dest_bucket: _FakeBucket, new_name: str) -> _FakeBlob:
        dest_bucket.objects[new_name] = src_blob._bucket.objects[src_blob.name]
        return dest_bucket.blob(new_name)


class _FakeGCSClient:
    """In-memory mock of google.cloud.storage.Client."""

    def __init__(self) -> None:
        self._buckets: dict[str, _FakeBucket] = {}

    def bucket(self, name: str) -> _FakeBucket:
        return self._buckets.setdefault(name, _FakeBucket())

    def list_blobs(self, bucket: _FakeBucket, prefix: str = "", delimiter: str | None = None):
        results = []
        for name in sorted(bucket.objects):
            if not name.startswith(prefix):
                continue
            rest = name[len(prefix) :]
            if delimiter and delimiter in rest:
                continue
            results.append(bucket.blob(name))
        return results


class _FakeGoogleAuthProvider(AuthProvider):
    """Test AuthProvider returning synthetic Google email claims per bearer token."""

    def __init__(self, tokens: dict[str, dict]) -> None:
        super().__init__(base_url="https://example.run.app", required_scopes=["openid"])
        self._tokens = tokens

    async def verify_token(self, token: str) -> AccessToken | None:
        claims = self._tokens.get(token)
        if claims is None:
            return None
        return AccessToken(
            token=token,
            client_id="test-client",
            scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
            claims=claims,
        )


def _call_tool(mcp, name: str, arguments: dict | None = None):
    """Invoke a FastMCP tool synchronously in tests."""
    return asyncio.run(mcp.call_tool(name, arguments or {}))


def _list_tools(mcp) -> set[str]:
    """List registered tool names across FastMCP."""
    tools = asyncio.run(mcp.list_tools())
    if isinstance(tools, dict):
        return set(tools.keys())
    return {t.name for t in tools}


def test_tool_surface_is_strictly_nine_tools(tmp_path: Path) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    assert _list_tools(mcp) == {
        "list_handoff_notes",
        "read_handoff_note",
        "save_handoff_note",
        "archive_handoff_note",
        "list_projects",
        "read_project_context",
        "save_project_plan",
        "read_project_plan",
        "archive_project_plan",
    }


def test_roundtrip_save_list_read_archive(tmp_path: Path) -> None:
    backend = LocalFilesystemBackend(str(tmp_path))
    mcp = create_server(backend)

    res = _call_tool(
        mcp,
        "save_handoff_note",
        {
            "filename": "EC plan - smoke test.md",
            "content": "# Smoke Test\n\nApproved plan from the web planner.\n",
            "status": "approved",
            "source": "web-planner",
        },
    )
    assert res.structured_content["saved"] == "EC plan - smoke test.md"
    assert res.structured_content["status"] == "approved"

    listed_all = _call_tool(mcp, "list_handoff_notes", {})
    assert listed_all.structured_content["result"] == ["EC plan - smoke test.md"]

    listed_ec = _call_tool(mcp, "list_handoff_notes", {"tag": "EC"})
    assert listed_ec.structured_content["result"] == ["EC plan - smoke test.md"]

    listed_ge = _call_tool(mcp, "list_handoff_notes", {"tag": "GE"})
    assert listed_ge.structured_content["result"] == []

    body = _call_tool(mcp, "read_handoff_note", {"filename": "EC plan - smoke test.md"}).content[0].text
    assert "status: approved" in body
    assert re.search(r"updated: \d{4}-\d{2}-\d{2} \d{2}:\d{2} [+-]\d{2}:\d{2}", body)
    assert "source: web-planner" in body

    arch1 = _call_tool(mcp, "archive_handoff_note", {"filename": "EC plan - smoke test.md"})
    assert arch1.structured_content["archived_to"] == "old/EC plan - smoke test.md"
    assert not (tmp_path / "EC plan - smoke test.md").exists()
    assert (tmp_path / "old" / "EC plan - smoke test.md").exists()

    # Second archive of the same filename must preserve both archived copies.
    _call_tool(
        mcp,
        "save_handoff_note",
        {
            "filename": "EC plan - smoke test.md",
            "content": "# Smoke Test v2\n\nUpdated body.\n",
            "status": "draft",
        },
    )
    arch2 = _call_tool(mcp, "archive_handoff_note", {"filename": "EC plan - smoke test.md"})
    assert arch2.structured_content["archived_to"].startswith("old/EC plan - smoke test (")
    assert len(list((tmp_path / "old").glob("EC plan - smoke test*.md"))) == 2


@pytest.mark.parametrize(
    "bad_filename",
    [
        "../Trading/secret.md",
        "subdir/GE note.md",
        "GE\\note.md",
        "no tag.md",
        "ge lowercase.md",
        "TOOLONG tag.md",
        "GE note.txt",
        "",
    ],
)
def test_rejects_bad_filenames_and_traversal(tmp_path: Path, bad_filename: str) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    with pytest.raises(Exception) as exc:
        _call_tool(
            mcp,
            "save_handoff_note",
            {"filename": bad_filename, "content": "# Test\n\nClean body.\n", "status": "draft"},
        )
    assert isinstance(exc.value, LintError) or "Filename" in str(exc.value)


@pytest.mark.parametrize(
    "secret_text",
    [
        "token is " + "sk-" + "proj1234567890abcdef",
        "hf token " + "hf_" + "abcdefghijklmnopqrstuvwxyz",
        "github " + "ghp_" + "1234567890abcdefghij1234",
        "aws " + "AKIA" + "IOSFODNN7EXAMPLE",
        "google " + "AIza" + "SyDummyKeyForUnitTest1234567890ABCDE",
        "oauth " + "GOCSPX-" + "AbCdEf1234567890_XyZ12345678",
        "ghfg " + "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnop",
        "-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END " + "PRIVATE KEY-----",
        "API_KEY = super_secret_value_123",
        "OPENAI_API_KEY=testvalue123456",
        "DB_PASSWORD=supersecret123",
        "GOOGLE_ACCESS_TOKEN=abcdef12345678",
        "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI123",
        "_API_KEY=secretvalue123",
    ],
)
def test_rejects_secrets(tmp_path: Path, secret_text: str) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    with pytest.raises(Exception) as exc:
        _call_tool(
            mcp,
            "save_handoff_note",
            {"filename": "GE test.md", "content": f"# Secret check\n\n{secret_text}\n", "status": "draft"},
        )
    assert "secret" in str(exc.value).lower()


@pytest.mark.parametrize("model_word", ["Gemini", "claude", "gpt-4", "Qwen2.5"])
def test_rejects_model_names_in_prose(tmp_path: Path, model_word: str) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    with pytest.raises(Exception) as exc:
        _call_tool(
            mcp,
            "save_handoff_note",
            {
                "filename": "GE model check.md",
                "content": f"# Plan\n\nDrafted by {model_word}.\n",
                "status": "draft",
            },
        )
    assert "role names" in str(exc.value).lower()


def test_allows_model_word_inside_url_target_and_blocks_oversize(tmp_path: Path) -> None:
    mcp = create_server(LocalFilesystemBackend(str(tmp_path)))
    res = _call_tool(
        mcp,
        "save_handoff_note",
        {
            "filename": "GE url check.md",
            "content": "# Plan\n\nSee [developer mode](https://gemini.google.com/devmode).\n",
            "status": "draft",
        },
    )
    assert res.structured_content["saved"] == "GE url check.md"

    oversize = "a" * (MAX_BYTES + 1)
    with pytest.raises(Exception) as exc:
        _call_tool(
            mcp,
            "save_handoff_note",
            {"filename": "GE oversize.md", "content": oversize, "status": "draft"},
        )
    assert "maximum size" in str(exc.value).lower()


def test_http_oauth_and_allowed_email_enforcement(tmp_path: Path) -> None:
    auth = _FakeGoogleAuthProvider(
        {
            "good-token": {"email": "owner@example.com", "email_verified": True},
            "wrong-user": {"email": "attacker@gmail.com", "email_verified": True},
            "unverified-user": {"email": "owner@example.com", "email_verified": False},
        }
    )
    app = create_app(
        backend=LocalFilesystemBackend(str(tmp_path)),
        auth=auth,
        allowed_email="owner@example.com",
    )

    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    with TestClient(app) as client:
        for health_path in ("/health", "/healthz"):
            health = client.get(health_path)
            assert health.status_code == 200
            assert health.json() == {"status": "ok", "backend": "local", "auth_mode": "google"}

        unauth = client.post("/mcp", json=init_payload, headers=headers)
        assert unauth.status_code == 401
        assert "www-authenticate" in {k.lower() for k in unauth.headers}

        wrong = client.post(
            "/mcp",
            json=init_payload,
            headers={**headers, "Authorization": "Bearer wrong-user"},
        )
        assert wrong.status_code == 403
        assert wrong.json()["error"] == "forbidden"

        unverified = client.post(
            "/mcp",
            json=init_payload,
            headers={**headers, "Authorization": "Bearer unverified-user"},
        )
        assert unverified.status_code == 403

        ok = client.post(
            "/mcp",
            json=init_payload,
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert ok.status_code == 200
        assert "ecosystem-hub-mcp" in ok.text

        # Stateless HTTP tool call without a session ID verifies check_allowed_email + tool routing.
        tool_call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "save_handoff_note",
                "arguments": {
                    "filename": "GE http test.md",
                    "content": "# HTTP Tool Test\n\nSaved through OAuth lock.\n",
                    "status": "approved",
                },
            },
        }
        called = client.post(
            "/mcp",
            json=tool_call,
            headers={**headers, "Authorization": "Bearer good-token"},
        )
        assert called.status_code == 200
        assert "GE http test.md" in called.text
        assert (tmp_path / "GE http test.md").exists()


def test_auth_config_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_MODE", "google")
    monkeypatch.delenv("OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("JWT_SIGNING_KEY", raising=False)
    monkeypatch.delenv("BASE_URL", raising=False)
    monkeypatch.delenv("ALLOWED_EMAIL", raising=False)
    with pytest.raises(RuntimeError) as exc:
        build_google_auth()
    assert "AUTH_MODE=google requires" in str(exc.value)

    monkeypatch.setenv("AUTH_MODE", "none")
    auth, email = build_google_auth(AuthConfig.from_env())
    assert auth is None
    assert email is None


def test_gcs_kv_store_cold_start_persistence_and_expiry() -> None:
    fake_client = _FakeGCSClient()
    store1 = GCSKeyValueStore("test-bucket", prefix="_oauth", client=fake_client)
    entry = ManagedEntry(
        value={"client_id": "dyn-123", "redirect_uris": ["https://example.com/cb"]},
        created_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
    )
    asyncio.run(store1._put_managed_entry(collection="mcp-oauth-clients", key="dyn-123", managed_entry=entry))

    # Simulate cold start with a brand-new store instance pointing at the same bucket.
    store2 = GCSKeyValueStore("test-bucket", prefix="_oauth", client=fake_client)
    loaded = asyncio.run(store2._get_managed_entry(collection="mcp-oauth-clients", key="dyn-123"))
    assert loaded is not None
    assert loaded.value_as_dict["client_id"] == "dyn-123"

    expired = ManagedEntry(
        value={"stale": True},
        created_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    asyncio.run(store2._put_managed_entry(collection="tokens", key="old-tok", managed_entry=expired))
    assert asyncio.run(store2._get_managed_entry(collection="tokens", key="old-tok")) is None

    assert asyncio.run(store2._delete_managed_entry(collection="mcp-oauth-clients", key="dyn-123")) is True
    assert asyncio.run(store2._delete_managed_entry(collection="mcp-oauth-clients", key="dyn-123")) is False


def test_gcs_kv_store_recovers_from_corrupted_json() -> None:
    fake_client = _FakeGCSClient()
    store = GCSKeyValueStore("test-bucket", prefix="_oauth", client=fake_client)
    blob_path = store._blob_path("tokens", "bad-tok")
    fake_client.bucket("test-bucket").blob(blob_path).upload_from_string("{not valid json")

    loaded = asyncio.run(store._get_managed_entry(collection="tokens", key="bad-tok"))
    assert loaded is None
    assert not fake_client.bucket("test-bucket").blob(blob_path).exists()


def test_gcs_backend_roundtrip_and_sync_to_local(tmp_path: Path) -> None:
    fake_client = _FakeGCSClient()
    gcs_backend = GCSBackend("test-bucket", prefix="_Handoff", client=fake_client)
    local_backend = LocalFilesystemBackend(str(tmp_path))

    gcs_backend.save_note(
        "EC plan - approved.md",
        "---\nstatus: approved\nupdated: 2026-12-02 12:25 +08:00\nsource: web-planner\n---\n\n# Plan\n\nUse the builder.\n",
    )
    gcs_backend.save_note(
        "EC plan - draft.md",
        "---\nstatus: draft\nupdated: 2026-12-02 12:25 +08:00\nsource: web-planner\n---\n\n# Draft\n\nStill drafting.\n",
    )
    gcs_backend.save_note(
        "EC plan - poisoned.md",
        "---\nstatus: approved\nupdated: 2026-12-02 12:25 +08:00\nsource: web-planner\n---\n\n# Bad\n\nWritten by Gemini.\n",
    )

    # Pre-existing local copy should be archived into old/ before replacement.
    local_backend.save_note("EC plan - approved.md", "# Old Local Version\n")

    summary = sync_gcs_to_local(gcs_backend, local_backend, status_filter="approved")
    assert summary["synced"] == ["EC plan - approved.md"]
    assert len(summary["archived_previous"]) == 1
    assert (tmp_path / "old" / "EC plan - approved.md").exists()
    assert summary["skipped_status"] == [{"filename": "EC plan - draft.md", "status": "draft"}]
    assert len(summary["rejected"]) == 1
    assert summary["rejected"][0]["filename"] == "EC plan - poisoned.md"
    assert not (tmp_path / "EC plan - poisoned.md").exists()

    # Re-syncing identical content reports unchanged.
    summary2 = sync_gcs_to_local(gcs_backend, local_backend, tag="EC", status_filter="approved")
    assert summary2["unchanged"] == ["EC plan - approved.md"]

    # GCSBackend archive preserves files in _Handoff/old/.
    archived_path = gcs_backend.archive_note("EC plan - draft.md")
    assert archived_path == "old/EC plan - draft.md"
    assert "EC plan - draft.md" not in gcs_backend.list_notes()


def test_handoff_tz_env_override(monkeypatch) -> None:
    monkeypatch.setenv("HANDOFF_TZ", "+08:00")
    out_plus8 = ensure_frontmatter(
        "# TZ Test\n\nBody.\n",
        status="draft",
        source="web-planner",
        now=datetime(2026, 12, 2, 0, 15, tzinfo=timezone.utc),
    )
    assert "updated: 2026-12-02 08:15 +08:00" in out_plus8

    monkeypatch.setenv("HANDOFF_TZ", "UTC")
    out_utc = ensure_frontmatter(
        "# TZ Test\n\nBody.\n",
        status="draft",
        source="web-planner",
        now=datetime(2026, 12, 2, 0, 15, tzinfo=timezone.utc),
    )
    assert "updated: 2026-12-02 00:15 +00:00" in out_utc
