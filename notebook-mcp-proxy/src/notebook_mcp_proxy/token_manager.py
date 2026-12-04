"""Proactive Google ADC token manager for long-running MCP stdio sessions."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Callable, Sequence

import google.auth
from google.auth.exceptions import DefaultCredentialsError, RefreshError, TransportError
from google.auth.transport.requests import Request

DEFAULT_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/notebook",
)


def parse_scopes_env(raw: str | None) -> tuple[str, ...]:
    """Parse a comma-separated OAuth scopes string, defaulting to DEFAULT_SCOPES."""
    if not raw or not raw.strip():
        return DEFAULT_SCOPES
    parsed = tuple(part.strip() for part in raw.split(",") if part.strip())
    return parsed or DEFAULT_SCOPES


def build_adc_relogin_hint(scopes: Sequence[str] = DEFAULT_SCOPES) -> str:
    """Return an actionable gcloud ADC login command covering the configured scopes."""
    joined = ",".join(s.strip() for s in scopes if s and s.strip()) or ",".join(DEFAULT_SCOPES)
    return f'Run: gcloud auth application-default login --scopes="{joined}"'


ADC_RELOGIN_HINT = build_adc_relogin_hint(DEFAULT_SCOPES)


class ADCAuthError(RuntimeError):
    """Raised when Google Application Default Credentials are missing or cannot refresh."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _adc_file_mtime() -> float | None:
    """Return the mtime of the active ADC file on disk, or None if unavailable."""
    env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if env_path:
        candidate = Path(env_path)
    else:
        cloudsdk_config = os.environ.get("CLOUDSDK_CONFIG", "").strip()
        if cloudsdk_config:
            candidate = Path(cloudsdk_config) / "application_default_credentials.json"
        elif os.name == "nt" and os.environ.get("APPDATA"):
            candidate = Path(os.environ["APPDATA"]) / "gcloud" / "application_default_credentials.json"
        else:
            candidate = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    try:
        return os.path.getmtime(candidate)
    except OSError:
        return None


class ADCTokenManager:
    """Loads Google ADC credentials and refreshes tokens before expiry under an async lock."""

    def __init__(
        self,
        scopes: Sequence[str] = DEFAULT_SCOPES,
        refresh_margin_seconds: int = 300,
        credentials: Any | None = None,
        request_factory: Callable[[], Any] = Request,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._scopes = tuple(scopes)
        self.relogin_hint = build_adc_relogin_hint(self._scopes)
        self._refresh_margin_seconds = max(0, int(refresh_margin_seconds))
        self._credentials = credentials
        self._injected = credentials is not None
        self._adc_mtime: float | None = None
        self._request_factory = request_factory
        self._now_fn = now_fn
        self._lock = asyncio.Lock()

    def _is_expiring(self, creds: Any) -> bool:
        if not getattr(creds, "token", None):
            return True
        if getattr(creds, "expired", False):
            return True
        expiry = getattr(creds, "expiry", None)
        if expiry is None:
            return False
        exp_utc = _normalize_utc(expiry)
        now_utc = _normalize_utc(self._now_fn())
        return (exp_utc - now_utc).total_seconds() <= self._refresh_margin_seconds

    async def get_token(self, *, force_refresh: bool = False) -> str:
        """Return a valid ADC bearer access token, refreshing proactively if needed."""
        async with self._lock:
            current_mtime: float | None = None
            if not self._injected:
                current_mtime = _adc_file_mtime()
                if force_refresh or current_mtime != self._adc_mtime:
                    self._credentials = None

            if self._credentials is None:
                try:
                    creds, _ = await asyncio.to_thread(
                        google.auth.default, scopes=list(self._scopes)
                    )
                    self._credentials = creds
                    if not self._injected:
                        self._adc_mtime = current_mtime
                except DefaultCredentialsError as exc:
                    raise ADCAuthError(
                        f"Google ADC credentials not found. {self.relogin_hint}"
                    ) from exc

            creds = self._credentials
            if force_refresh or self._is_expiring(creds):
                try:
                    await asyncio.to_thread(creds.refresh, self._request_factory())
                except (RefreshError, TransportError) as exc:
                    raise ADCAuthError(
                        f"Failed to refresh Google ADC token ({exc}). {self.relogin_hint}"
                    ) from exc

            token = getattr(creds, "token", None)
            if not token:
                raise ADCAuthError(f"Google ADC returned an empty token. {self.relogin_hint}")
            return str(token)
