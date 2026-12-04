"""Unit tests for notebook-mcp-proxy proactive ADC refresh and stdio framing."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json

from google.auth.exceptions import RefreshError, TransportError
import httpx

from notebook_mcp_proxy.proxy import NotebookMCPProxy
from notebook_mcp_proxy.token_manager import (
    ADCAuthError,
    ADCTokenManager,
    DEFAULT_SCOPES,
    parse_scopes_env,
)


class _FakeCredentials:
    """Mimics google.auth credentials with timezone-naive UTC expiry."""

    def __init__(self, initial_now_utc: datetime) -> None:
        self._now = initial_now_utc
        self.token = "tok-1"
        self.expired = False
        # google-auth stores naive UTC datetimes in creds.expiry.
        self.expiry = (initial_now_utc + timedelta(minutes=60)).replace(tzinfo=None)
        self.refresh_calls = 0

    def advance(self, now_utc: datetime) -> None:
        self._now = now_utc

    def refresh(self, _request) -> None:
        self.refresh_calls += 1
        self.token = f"tok-{self.refresh_calls + 1}"
        self.expired = False
        self.expiry = (self._now + timedelta(minutes=60)).replace(tzinfo=None)


class _MemoryLineReader:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if not self._lines:
            return b""
        return self._lines.pop(0)


class _MemoryLineWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    async def drain(self) -> None:
        return None


def test_proactive_refresh_naive_utc_expiry_and_65min_jump() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(
        refresh_margin_seconds=300,
        credentials=creds,
        request_factory=lambda: object(),
        now_fn=lambda: clock[0],
    )

    # 60 minutes left (> 300s margin): no refresh yet.
    assert asyncio.run(mgr.get_token()) == "tok-1"
    assert creds.refresh_calls == 0

    # 56 minutes elapsed (4 minutes left <= 300s margin): proactive refresh fires.
    clock[0] = clock[0] + timedelta(minutes=56)
    creds.advance(clock[0])
    assert asyncio.run(mgr.get_token()) == "tok-2"
    assert creds.refresh_calls == 1

    # Jump another +65 minutes past the second token's lifetime: refreshes cleanly again.
    clock[0] = clock[0] + timedelta(minutes=65)
    creds.advance(clock[0])
    assert asyncio.run(mgr.get_token()) == "tok-3"
    assert creds.refresh_calls == 2


def test_retry_once_on_401() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(
        refresh_margin_seconds=300,
        credentials=creds,
        request_factory=lambda: object(),
        now_fn=lambda: clock[0],
    )
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers["Authorization"]
        seen_auth.append(auth)
        if auth == "Bearer tok-1":
            return httpx.Response(401, json={"error": "expired"})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(
        endpoint="https://notebook.googleapis.com/mcp",
        quota_project="demo-project",
        token_manager=mgr,
        http_client=client,
    )

    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    assert seen_auth == ["Bearer tok-1", "Bearer tok-2"]
    assert out == [{"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}]
    assert creds.refresh_calls == 1


def test_forwards_quota_project_session_id_and_handles_notifications() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])
    captured: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(dict(request.headers))
        body = json.loads(request.content)
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "sess-99"},
                json={"jsonrpc": "2.0", "id": 1, "result": {}},
            )
        return httpx.Response(202)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(
        endpoint="https://notebook.googleapis.com/mcp",
        quota_project="demo-project",
        token_manager=mgr,
        http_client=client,
    )

    r1 = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"}))
    r2 = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    assert len(r1) == 1
    assert r2 == []
    assert captured[0]["x-goog-user-project"] == "demo-project"
    assert captured[1]["mcp-session-id"] == "sess-99"


def test_parses_sse_stream_response() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])

    sse_body = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":7,"result":{"tools":[{"name":"list_notebooks"}]}}\n\n'
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=sse_body,
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)
    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}))
    assert out == [{"jsonrpc": "2.0", "id": 7, "result": {"tools": [{"name": "list_notebooks"}]}}]


def test_insufficient_scope_hint_and_missing_adc_error() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "id": 3,
                "jsonrpc": "2.0",
                "result": {
                    "content": [{"type": "text", "text": "Request had insufficient authentication scopes."}],
                    "isError": True,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)
    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call"}))
    combined = " ".join(item["text"] for item in out[0]["result"]["content"])
    assert "auth/notebook" in combined

    class _BrokenCreds:
        token = None
        expired = True
        expiry = None

        def refresh(self, _request) -> None:
            raise RefreshError("revoked")

    broken_mgr = ADCTokenManager(credentials=_BrokenCreds(), request_factory=lambda: object())
    broken_proxy = NotebookMCPProxy(token_manager=broken_mgr, http_client=client)
    err_out = asyncio.run(broken_proxy.handle_message({"jsonrpc": "2.0", "id": 9, "method": "tools/list"}))
    assert err_out[0]["error"]["code"] == -32001
    assert "gcloud auth application-default login" in err_out[0]["error"]["message"]


def test_stdio_framing_zero_stdout_pollution() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])

    def handler(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": msg["method"]}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)

    reader = _MemoryLineReader(
        [
            b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n',
            b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
            b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
        ]
    )
    writer = _MemoryLineWriter()
    asyncio.run(proxy.serve_streams(reader, writer))

    lines = [json.loads(chunk.decode("utf-8")) for chunk in writer.chunks]
    assert lines == [
        {"jsonrpc": "2.0", "id": 1, "result": {"ok": "initialize"}},
        {"jsonrpc": "2.0", "id": 2, "result": {"ok": "tools/list"}},
    ]


def test_reloads_adc_from_disk_on_force_refresh(monkeypatch, tmp_path) -> None:
    adc_file = tmp_path / "adc.json"
    adc_file.write_text('{"v": 1}', encoding="utf-8")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc_file))

    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    load_calls = 0

    class _DiskCreds(_FakeCredentials):
        def __init__(self, initial_token: str) -> None:
            super().__init__(clock[0])
            self.token = initial_token

    def fake_default(*, scopes=None):
        nonlocal load_calls
        load_calls += 1
        return _DiskCreds(f"disk-{load_calls}"), "demo-project"

    monkeypatch.setattr("notebook_mcp_proxy.token_manager.google.auth.default", fake_default)

    mgr = ADCTokenManager(credentials=None, request_factory=lambda: object(), now_fn=lambda: clock[0])
    assert asyncio.run(mgr.get_token()) == "disk-1"
    assert load_calls == 1

    # force_refresh reloads credentials via google.auth.default and refreshes once.
    tok2 = asyncio.run(mgr.get_token(force_refresh=True))
    assert load_calls == 2
    assert tok2 == "tok-2"


def test_malformed_sse_frame_returns_jsonrpc_error_without_crashing() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            502,
            headers={"Content-Type": "text/event-stream"},
            text="data: <html>502 Bad Gateway</html>\n\n",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)
    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}))
    assert len(out) == 1
    assert out[0]["error"]["code"] == -32001
    assert "Upstream SSE HTTP 502" in out[0]["error"]["message"]


def test_clears_stale_session_id_and_retries_on_404() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])
    seen_sessions: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sid = request.headers.get("mcp-session-id")
        seen_sessions.append(sid)
        if sid == "stale-sess":
            return httpx.Response(404, json={"error": "session expired"})
        return httpx.Response(
            200,
            headers={"Mcp-Session-Id": "fresh-sess"},
            json={"jsonrpc": "2.0", "id": 12, "result": {"ok": True}},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)
    proxy._session_id = "stale-sess"
    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 12, "method": "tools/list"}))
    assert seen_sessions == ["stale-sess", None]
    assert proxy._session_id == "fresh-sess"
    assert out == [{"jsonrpc": "2.0", "id": 12, "result": {"ok": True}}]


def test_adc_file_mtime_respects_cloudsdk_config(monkeypatch, tmp_path) -> None:
    from notebook_mcp_proxy.token_manager import _adc_file_mtime

    cfg_dir = tmp_path / "custom-gcloud"
    cfg_dir.mkdir()
    adc = cfg_dir / "application_default_credentials.json"
    adc.write_text('{"type": "authorized_user"}', encoding="utf-8")

    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(cfg_dir))
    assert _adc_file_mtime() is not None


def test_recovers_from_simultaneous_401_and_404_stale_session() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])
    calls: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers["Authorization"]
        sid = request.headers.get("mcp-session-id")
        calls.append((auth, sid))
        if auth == "Bearer tok-1":
            return httpx.Response(401, json={"error": "expired token"})
        if sid == "stale-sess":
            return httpx.Response(404, json={"error": "stale session"})
        return httpx.Response(
            200,
            headers={"Mcp-Session-Id": "fresh-sess"},
            json={"jsonrpc": "2.0", "id": 15, "result": {"ok": True}},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)
    proxy._session_id = "stale-sess"
    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 15, "method": "tools/list"}))
    assert calls == [
        ("Bearer tok-1", "stale-sess"),
        ("Bearer tok-2", "stale-sess"),
        ("Bearer tok-2", None),
    ]
    assert proxy._session_id == "fresh-sess"
    assert out == [{"jsonrpc": "2.0", "id": 15, "result": {"ok": True}}]


def test_transport_error_during_adc_refresh_returns_jsonrpc_error() -> None:
    import pytest

    class _FlakyCreds:
        token = None
        expired = True
        expiry = None

        def refresh(self, _request) -> None:
            raise TransportError("temporary DNS failure")

    mgr = ADCTokenManager(credentials=_FlakyCreds(), request_factory=lambda: object())
    with pytest.raises(ADCAuthError, match="temporary DNS failure"):
        asyncio.run(mgr.get_token())

    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _req: httpx.Response(200)))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)
    out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 21, "method": "tools/list"}))
    assert len(out) == 1
    assert out[0]["error"]["code"] == -32001
    assert "temporary DNS failure" in out[0]["error"]["message"]
    # Notifications still return [] cleanly without crashing stdio.
    assert asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})) == []


def test_non_jsonrpc_rest_error_dict_wrapped_and_notification_suppressed() -> None:
    clock = [datetime(2026, 12, 2, 6, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(credentials=creds, request_factory=lambda: object(), now_fn=lambda: clock[0])

    def handler(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if msg.get("id") == 43:
            return httpx.Response(400, json={"error": "bad_request"})
        return httpx.Response(
            403,
            json={
                "error": {
                    "code": 403,
                    "message": "Request had insufficient authentication scopes.",
                    "status": "PERMISSION_DENIED",
                }
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(token_manager=mgr, http_client=client)

    out_req = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 42, "method": "tools/list"}))
    assert len(out_req) == 1
    assert out_req[0]["jsonrpc"] == "2.0"
    assert out_req[0]["id"] == 42
    assert out_req[0]["error"]["code"] == -32001
    assert "Upstream HTTP 403" in out_req[0]["error"]["message"]
    assert "insufficient authentication scopes" in out_req[0]["error"]["message"]
    assert "auth/notebook" in out_req[0]["error"]["message"]

    out_str = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 43, "method": "tools/list"}))
    assert out_str == [
        {
            "jsonrpc": "2.0",
            "id": 43,
            "error": {"code": -32001, "message": "Upstream HTTP 400: bad_request"},
        }
    ]

    out_notif = asyncio.run(
        proxy.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    )
    assert out_notif == []


def test_parse_scopes_env_and_colab_custom_scope_hint() -> None:
    assert parse_scopes_env(None) == DEFAULT_SCOPES
    assert parse_scopes_env(" , ") == DEFAULT_SCOPES

    colab_scopes = parse_scopes_env(
        "https://www.googleapis.com/auth/cloud-platform, https://www.googleapis.com/auth/colaboratory"
    )
    assert colab_scopes == (
        "https://www.googleapis.com/auth/cloud-platform",
        "https://www.googleapis.com/auth/colaboratory",
    )

    clock = [datetime(2026, 12, 4, 7, 0, 0, tzinfo=timezone.utc)]
    creds = _FakeCredentials(clock[0])
    mgr = ADCTokenManager(
        scopes=colab_scopes,
        credentials=creds,
        request_factory=lambda: object(),
        now_fn=lambda: clock[0],
    )

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        msg = json.loads(request.content)
        if msg["method"] == "tools/list":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "list_runtimes"}]}},
            )
        return httpx.Response(
            403,
            json={
                "id": msg["id"],
                "jsonrpc": "2.0",
                "result": {
                    "content": [{"type": "text", "text": "Request had insufficient authentication scopes."}],
                    "isError": True,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = NotebookMCPProxy(
        endpoint="https://colaboratory.googleapis.com/mcp",
        token_manager=mgr,
        http_client=client,
    )

    ok_out = asyncio.run(proxy.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    assert ok_out == [{"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "list_runtimes"}]}}]
    assert seen_urls == ["https://colaboratory.googleapis.com/mcp"]

    err_out = asyncio.run(
        proxy.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_runtimes"}})
    )
    combined = " ".join(item["text"] for item in err_out[0]["result"]["content"])
    assert "auth/colaboratory" in combined
    assert "auth/notebook" not in combined
