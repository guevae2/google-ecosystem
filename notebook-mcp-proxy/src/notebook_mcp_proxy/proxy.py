"""Stdio-to-StreamableHTTP MCP proxy with proactive ADC token refresh."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Protocol

import httpx

from .token_manager import ADCAuthError, ADC_RELOGIN_HINT, ADCTokenManager, parse_scopes_env

DEFAULT_ENDPOINT = "https://notebook.googleapis.com/mcp"


class LineReader(Protocol):
    async def readline(self) -> bytes:
        ...


class LineWriter(Protocol):
    def write(self, data: bytes) -> Any:
        ...

    async def drain(self) -> Any:
        ...


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _parse_sse_json_messages(text: str) -> list[dict[str, Any]]:
    """Extract JSON-RPC objects from an HTTP text/event-stream response safely."""
    messages: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        raw = "\n".join(data_lines).strip()
        data_lines.clear()
        if not raw or raw == "[DONE]":
            return
        try:
            parsed = json.loads(raw)
        except ValueError:
            return
        if isinstance(parsed, dict):
            messages.append(parsed)
        elif isinstance(parsed, list):
            messages.extend(item for item in parsed if isinstance(item, dict))

    for line in text.splitlines():
        if not line.strip():
            _flush()
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    _flush()
    return messages


def _append_scope_hint_if_needed(
    msg: dict[str, Any],
    *,
    relogin_hint: str = ADC_RELOGIN_HINT,
) -> dict[str, Any]:
    """Attach an actionable ADC scope re-login hint when upstream reports missing scope."""
    serialized = json.dumps(msg).lower()
    if "insufficient authentication scopes" not in serialized:
        return msg

    patched = dict(msg)
    hint = f" {relogin_hint}"
    if isinstance(patched.get("error"), dict):
        err = dict(patched["error"])
        err["message"] = f"{err.get('message', '')}{hint}".strip()
        patched["error"] = err
    elif isinstance(patched.get("result"), dict):
        res = dict(patched["result"])
        content = res.get("content")
        if isinstance(content, list):
            res["content"] = [*content, {"type": "text", "text": hint.strip()}]
            patched["result"] = res
    return patched


def _wrap_non_jsonrpc_dict(
    req_id: Any,
    status_code: int,
    data: dict[str, Any],
    *,
    relogin_hint: str = ADC_RELOGIN_HINT,
) -> dict[str, Any]:
    """Wrap non-JSON-RPC upstream JSON dicts (such as Google REST errors) in a JSON-RPC error."""
    err_field = data.get("error")
    if isinstance(err_field, dict) and err_field.get("message"):
        detail = str(err_field["message"]).strip()
    elif isinstance(err_field, str) and err_field.strip():
        detail = err_field.strip()
    elif isinstance(data.get("message"), str) and data["message"].strip():
        detail = data["message"].strip()
    else:
        detail = json.dumps(data, separators=(",", ":"))[:300]

    wrapped = _jsonrpc_error(req_id, -32001, f"Upstream HTTP {status_code}: {detail}")
    if "insufficient authentication scopes" in json.dumps(data).lower():
        wrapped["error"]["message"] = f"{wrapped['error']['message']} {relogin_hint}".strip()
    return wrapped


class NotebookMCPProxy:
    """Forwards stdio JSON-RPC messages to a StreamableHTTP MCP server with ADC auth."""

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_ENDPOINT,
        quota_project: str | None = None,
        token_manager: ADCTokenManager | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._endpoint = endpoint
        self._quota_project = quota_project.strip() if quota_project else None
        self._token_manager = token_manager or ADCTokenManager()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=timeout_seconds)
        self._session_id: str | None = None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _build_headers(self, token: str) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._quota_project:
            headers["x-goog-user-project"] = self._quota_project
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _post_once(self, payload: bytes, *, force_refresh: bool) -> httpx.Response:
        token = await self._token_manager.get_token(force_refresh=force_refresh)
        return await self._client.post(
            self._endpoint,
            content=payload,
            headers=self._build_headers(token),
        )

    async def handle_message(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        """Forward a single JSON-RPC message and return 0 or more JSON-RPC responses."""
        req_id = message.get("id")
        is_notification = "id" not in message
        payload = json.dumps(message, separators=(",", ":")).encode("utf-8")

        try:
            resp = await self._post_once(payload, force_refresh=False)
            if resp.status_code == 401:
                resp = await self._post_once(payload, force_refresh=True)
            if resp.status_code == 404 and self._session_id is not None:
                self._session_id = None
                resp = await self._post_once(payload, force_refresh=False)
        except ADCAuthError as exc:
            return [] if is_notification else [_jsonrpc_error(req_id, -32001, str(exc))]
        except httpx.HTTPError as exc:
            return (
                []
                if is_notification
                else [_jsonrpc_error(req_id, -32001, f"Upstream HTTP error: {exc}")]
            )

        session_id = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if session_id:
            self._session_id = session_id

        if is_notification and resp.status_code in (200, 202, 204) and not resp.text.strip():
            return []

        content_type = (resp.headers.get("Content-Type") or "").lower()
        relogin_hint = getattr(self._token_manager, "relogin_hint", ADC_RELOGIN_HINT)

        if "text/event-stream" in content_type:
            parsed = _parse_sse_json_messages(resp.text)
            if parsed:
                return [_append_scope_hint_if_needed(m, relogin_hint=relogin_hint) for m in parsed]
            if is_notification:
                return []
            snippet = resp.text[:300].strip()
            return [_jsonrpc_error(req_id, -32001, f"Upstream SSE HTTP {resp.status_code}: {snippet}")]

        if not resp.text.strip():
            if is_notification:
                return []
            return [_jsonrpc_error(req_id, -32001, f"Upstream HTTP {resp.status_code} with empty body")]

        try:
            data = resp.json()
        except ValueError:
            if is_notification:
                return []
            snippet = resp.text[:300].strip()
            return [_jsonrpc_error(req_id, -32001, f"Upstream HTTP {resp.status_code}: {snippet}")]

        if isinstance(data, dict):
            if "jsonrpc" not in data:
                if is_notification:
                    return []
                return [_wrap_non_jsonrpc_dict(req_id, resp.status_code, data, relogin_hint=relogin_hint)]
            return [_append_scope_hint_if_needed(data, relogin_hint=relogin_hint)]
        if isinstance(data, list):
            return [
                _append_scope_hint_if_needed(m, relogin_hint=relogin_hint)
                for m in data
                if isinstance(m, dict)
            ]
        return [] if is_notification else [_jsonrpc_error(req_id, -32001, "Invalid upstream JSON")]

    async def serve_streams(self, reader: LineReader, writer: LineWriter) -> None:
        """Process newline-delimited JSON-RPC messages from reader until EOF."""
        while True:
            raw_line = await reader.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError as exc:
                out = json.dumps(_jsonrpc_error(None, -32700, f"Parse error: {exc}")).encode("utf-8") + b"\n"
                writer.write(out)
                await writer.drain()
                continue

            if not isinstance(msg, dict):
                out = json.dumps(_jsonrpc_error(None, -32600, "Invalid Request")).encode("utf-8") + b"\n"
                writer.write(out)
                await writer.drain()
                continue

            responses = await self.handle_message(msg)
            for resp_msg in responses:
                out = json.dumps(resp_msg, separators=(",", ":")).encode("utf-8") + b"\n"
                writer.write(out)
            if responses:
                await writer.drain()


class _StdinLineReader:
    """Thread-backed async line reader for sys.stdin.buffer (works with files and pipes)."""

    async def readline(self) -> bytes:
        return await asyncio.to_thread(sys.stdin.buffer.readline)


class _StdoutLineWriter:
    """Unbuffered binary writer for sys.stdout.buffer."""

    def write(self, data: bytes) -> None:
        sys.stdout.buffer.write(data)

    async def drain(self) -> None:
        await asyncio.to_thread(sys.stdout.buffer.flush)


async def _run_stdio() -> None:
    endpoint = os.environ.get("NOTEBOOK_MCP_ENDPOINT", DEFAULT_ENDPOINT).strip() or DEFAULT_ENDPOINT
    quota_project = (
        os.environ.get("NOTEBOOK_GCP_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
        or ""
    ).strip() or None
    margin = int(os.environ.get("NOTEBOOK_REFRESH_MARGIN_SECONDS", "300"))
    scopes = parse_scopes_env(os.environ.get("NOTEBOOK_ADC_SCOPES"))

    token_manager = ADCTokenManager(scopes=scopes, refresh_margin_seconds=margin)
    proxy = NotebookMCPProxy(
        endpoint=endpoint,
        quota_project=quota_project,
        token_manager=token_manager,
    )
    try:
        await proxy.serve_streams(_StdinLineReader(), _StdoutLineWriter())
    finally:
        await proxy.aclose()


def main() -> None:
    """Entrypoint for the notebook-mcp-proxy stdio server."""
    try:
        asyncio.run(_run_stdio())
    except KeyboardInterrupt:
        print("notebook-mcp-proxy interrupted", file=sys.stderr)


if __name__ == "__main__":
    main()
