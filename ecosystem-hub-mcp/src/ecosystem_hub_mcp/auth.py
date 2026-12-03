"""Google OAuth 2.1, persistent GCS DCR storage, and single-user email lock."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
import re
from typing import Any

from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.dependencies import get_access_token
from key_value.aio.stores.base import BaseStore
from key_value.aio._utils.managed_entry import ManagedEntry
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE_COLLECTION_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_collection_name(collection: str) -> str:
    cleaned = SAFE_COLLECTION_RE.sub("_", collection.strip("/")) or "default"
    return cleaned[:120]


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw)


class GCSKeyValueStore(BaseStore):
    """Persistent AsyncKeyValue store backed by Google Cloud Storage for OAuth state."""

    def __init__(self, bucket_name: str, prefix: str = "_oauth", client=None) -> None:
        super().__init__()
        from google.cloud import storage

        clean_prefix = prefix.strip("/")
        if not clean_prefix or ".." in clean_prefix:
            raise ValueError("GCS OAuth prefix must be a non-empty relative folder name.")
        self._prefix = clean_prefix
        self._client = client or storage.Client()
        self._bucket = self._client.bucket(bucket_name)

    def _blob_path(self, collection: str, key: str) -> str:
        safe_col = _safe_collection_name(collection)
        key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return f"{self._prefix}/{safe_col}/{key_hash}.json"

    def _sync_get(self, collection: str, key: str) -> ManagedEntry | None:
        blob = self._bucket.blob(self._blob_path(collection, key))
        if not blob.exists():
            return None
        try:
            payload = json.loads(blob.download_as_text(encoding="utf-8"))
            entry = ManagedEntry(
                value=payload["value"],
                created_at=_parse_iso_dt(payload.get("created_at")),
                expires_at=_parse_iso_dt(payload.get("expires_at")),
            )
        except (ValueError, KeyError, TypeError):
            try:
                blob.delete()
            except Exception:
                pass
            return None
        if entry.is_expired:
            try:
                blob.delete()
            except Exception:
                pass
            return None
        return entry

    def _sync_put(self, collection: str, key: str, managed_entry: ManagedEntry) -> None:
        blob = self._bucket.blob(self._blob_path(collection, key))
        envelope = {
            "value": managed_entry.value_as_dict,
            "created_at": managed_entry.created_at_isoformat,
            "expires_at": managed_entry.expires_at_isoformat,
        }
        blob.upload_from_string(
            json.dumps(envelope, separators=(",", ":")),
            content_type="application/json; charset=utf-8",
        )

    def _sync_delete(self, collection: str, key: str) -> bool:
        blob = self._bucket.blob(self._blob_path(collection, key))
        if not blob.exists():
            return False
        blob.delete()
        return True

    async def _get_managed_entry(self, *, collection: str, key: str) -> ManagedEntry | None:
        return await asyncio.to_thread(self._sync_get, collection, key)

    async def _put_managed_entry(
        self,
        *,
        collection: str,
        key: str,
        managed_entry: ManagedEntry,
    ) -> None:
        await asyncio.to_thread(self._sync_put, collection, key, managed_entry)

    async def _delete_managed_entry(self, *, key: str, collection: str) -> bool:
        return await asyncio.to_thread(self._sync_delete, collection, key)


def _extract_verified_email(access_token: Any) -> tuple[str, bool]:
    claims = getattr(access_token, "claims", None) or {}
    email = str(claims.get("email") or "").strip().lower()
    raw_verified = claims.get("email_verified")
    if isinstance(raw_verified, bool):
        verified = raw_verified
    elif isinstance(raw_verified, str):
        verified = raw_verified.strip().lower() == "true"
    else:
        verified = False
    return email, verified


def check_allowed_email(allowed_email: str | None) -> None:
    """Defense-in-depth tool guard verifying the active token belongs to allowed_email."""
    if not allowed_email:
        return
    token = get_access_token()
    if token is None:
        raise PermissionError("401 Unauthorized: missing bearer access token.")
    email, verified = _extract_verified_email(token)
    if not verified or email != allowed_email.strip().lower():
        raise PermissionError("403 Forbidden: Google account is not authorized.")


class AllowedEmailMiddleware:
    """Pure ASGI middleware enforcing an exact verified Google email allowlist on /mcp."""

    def __init__(self, app: ASGIApp, allowed_email: str, mcp_path: str = "/mcp") -> None:
        self.app = app
        self.allowed_email = allowed_email.strip().lower()
        self.mcp_path = mcp_path.rstrip("/") or "/mcp"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = (scope.get("path") or "").rstrip("/") or "/"
            if path == self.mcp_path or path.startswith(self.mcp_path + "/"):
                user = scope.get("user")
                access_token = getattr(user, "access_token", None) if user is not None else None
                if access_token is not None:
                    email, verified = _extract_verified_email(access_token)
                    if not verified or email != self.allowed_email:
                        response = JSONResponse(
                            {
                                "error": "forbidden",
                                "detail": "Google account is not authorized for this handoff server.",
                            },
                            status_code=403,
                        )
                        await response(scope, receive, send)
                        return
        await self.app(scope, receive, send)


@dataclass(frozen=True)
class AuthConfig:
    """Validated OAuth configuration loaded from environment variables."""

    mode: str
    client_id: str = ""
    client_secret: str = ""
    jwt_signing_key: str = ""
    base_url: str = ""
    allowed_email: str = ""
    gcs_bucket: str = ""
    oauth_prefix: str = "_oauth"

    @classmethod
    def from_env(cls) -> AuthConfig:
        mode = os.environ.get("AUTH_MODE", "none").strip().lower() or "none"
        if mode not in {"none", "google"}:
            raise RuntimeError(f"Unsupported AUTH_MODE '{mode}'. Expected 'none' or 'google'.")

        cfg = cls(
            mode=mode,
            client_id=os.environ.get("OAUTH_CLIENT_ID", "").strip(),
            client_secret=os.environ.get("OAUTH_CLIENT_SECRET", "").strip(),
            jwt_signing_key=os.environ.get("JWT_SIGNING_KEY", "").strip(),
            base_url=os.environ.get("BASE_URL", "").strip().rstrip("/"),
            allowed_email=os.environ.get("ALLOWED_EMAIL", "").strip().lower(),
            gcs_bucket=os.environ.get("HANDOFF_GCS_BUCKET", "").strip(),
            oauth_prefix=os.environ.get("HANDOFF_OAUTH_PREFIX", "_oauth").strip("/") or "_oauth",
        )
        if mode == "google":
            missing = [
                name
                for name, val in (
                    ("OAUTH_CLIENT_ID", cfg.client_id),
                    ("OAUTH_CLIENT_SECRET", cfg.client_secret),
                    ("JWT_SIGNING_KEY", cfg.jwt_signing_key),
                    ("BASE_URL", cfg.base_url),
                    ("ALLOWED_EMAIL", cfg.allowed_email),
                )
                if not val
            ]
            if missing:
                raise RuntimeError(
                    "AUTH_MODE=google requires non-empty environment variables: " + ", ".join(missing)
                )
        return cfg


def build_google_auth(config: AuthConfig | None = None) -> tuple[GoogleProvider | None, str | None]:
    """Build FastMCP GoogleProvider and allowed email from validated config (fail-closed)."""
    cfg = config or AuthConfig.from_env()
    if cfg.mode == "none":
        return None, None

    client_storage = (
        GCSKeyValueStore(bucket_name=cfg.gcs_bucket, prefix=cfg.oauth_prefix)
        if cfg.gcs_bucket
        else None
    )

    provider = GoogleProvider(
        client_id=cfg.client_id,
        client_secret=cfg.client_secret,
        base_url=cfg.base_url,
        required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
        jwt_signing_key=cfg.jwt_signing_key,
        client_storage=client_storage,
        cache_ttl_seconds=300,
        token_expiry_threshold_seconds=120,
        require_authorization_consent="remember",
    )
    return provider, cfg.allowed_email
