"""Google Drive OAuth URL generation and local token persistence.

This module owns the credential boundary for the Phase 2 Google Drive
connector. It handles the OAuth handshake, persists token JSON locally,
and refreshes expired access tokens before the connector lists or
downloads any Drive files.

The service accepts all configuration through its constructor. Runtime
callers use values from ``app.core.config.settings`` while tests pass
temporary paths and fake credentials without touching real Google
accounts.
"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.config import settings

GOOGLE_DRIVE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_DRIVE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_AUTH_SCOPES = (
    "https://www.googleapis.com/auth/drive.readonly",
)


class GoogleDriveAuthError(RuntimeError):
    """Raised when Google Drive OAuth cannot proceed safely."""


class GoogleDriveAuthService:
    """Build OAuth URLs, exchange callback codes, and manage saved tokens."""

    def __init__(
        self,
        google_drive_client_id: str | None = None,
        google_drive_client_secret: str | None = None,
        google_drive_redirect_uri: str | None = None,
        google_drive_token_path: str | Path | None = None,
    ) -> None:
        """Create an auth service using explicit or environment-backed config.

        Args:
            google_drive_client_id: OAuth client ID from Google Cloud.
            google_drive_client_secret: OAuth client secret from Google Cloud.
            google_drive_redirect_uri: Redirect URI registered for the app.
            google_drive_token_path: Local JSON file for OAuth token payloads.
        """
        self.google_drive_client_id = (
            google_drive_client_id
            if google_drive_client_id is not None
            else settings.google_drive_client_id
        )
        self.google_drive_client_secret = (
            google_drive_client_secret
            if google_drive_client_secret is not None
            else settings.google_drive_client_secret
        )
        self.google_drive_redirect_uri = (
            google_drive_redirect_uri
            if google_drive_redirect_uri is not None
            else settings.google_drive_redirect_uri
        )
        token_path = (
            google_drive_token_path
            if google_drive_token_path is not None
            else settings.google_drive_token_path
        )
        self.google_drive_token_path = Path(token_path)

    def build_authorization_url(self, state: str | None = None) -> str:
        """Return the browser URL that starts Google Drive OAuth."""
        self._require_oauth_config()
        params = {
            "client_id": self.google_drive_client_id,
            "redirect_uri": self.google_drive_redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_DRIVE_AUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
        }
        if state:
            params["state"] = state
        return f"{GOOGLE_DRIVE_AUTH_URL}?{urlencode(params)}"

    async def exchange_code_for_token(
        self,
        code: str,
        http_client: httpx.AsyncClient,
    ) -> dict[str, Any]:
        """Exchange an OAuth callback code and persist Google's token JSON."""
        self._require_oauth_config()
        response = await http_client.post(
            GOOGLE_DRIVE_TOKEN_URL,
            data={
                "code": code,
                "client_id": self.google_drive_client_id,
                "client_secret": self.google_drive_client_secret,
                "redirect_uri": self.google_drive_redirect_uri,
                "grant_type": "authorization_code",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response.raise_for_status()
        token_payload = response.json()
        self.save_token(token_payload)
        return token_payload

    def save_token(self, token_payload: dict[str, Any]) -> None:
        """Persist a Google OAuth token payload as local JSON."""
        self.google_drive_token_path.parent.mkdir(parents=True, exist_ok=True)
        normalized_payload = self._normalize_token_payload(token_payload)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        mode = 0o600
        fd = os.open(self.google_drive_token_path, flags, mode)
        with open(fd, "w", encoding="utf-8") as token_file:
            json.dump(normalized_payload, token_file, indent=2, sort_keys=True)

    def load_token(self) -> dict[str, Any] | None:
        """Load the local Google OAuth token JSON if it exists."""
        if not self.google_drive_token_path.exists():
            return None
        return json.loads(self.google_drive_token_path.read_text(encoding="utf-8"))

    def has_token(self) -> bool:
        """Return whether a local Google OAuth token file exists."""
        return self.load_token() is not None

    async def get_access_token(self, http_client: httpx.AsyncClient) -> str:
        """Return a usable access token, refreshing the saved one if needed."""
        token_payload = self.load_token()
        if token_payload is None:
            raise GoogleDriveAuthError("Google Drive is not connected")

        access_token = token_payload.get("access_token")
        if access_token and not self._token_expired(token_payload):
            return str(access_token)

        refresh_token = token_payload.get("refresh_token")
        if not refresh_token:
            raise GoogleDriveAuthError("Google Drive token expired and cannot refresh")

        refreshed_payload = await self._refresh_access_token(
            http_client=http_client,
            refresh_token=str(refresh_token),
        )
        return str(refreshed_payload["access_token"])

    async def _refresh_access_token(
        self,
        *,
        http_client: httpx.AsyncClient,
        refresh_token: str,
    ) -> dict[str, Any]:
        """Exchange a saved refresh token for a fresh access token."""
        self._require_oauth_config()
        response = await http_client.post(
            GOOGLE_DRIVE_TOKEN_URL,
            data={
                "client_id": self.google_drive_client_id,
                "client_secret": self.google_drive_client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response.raise_for_status()
        refreshed_payload = response.json()
        existing_payload = self.load_token() or {}
        existing_payload.pop("expires_at", None)
        merged_payload = {
            **existing_payload,
            **refreshed_payload,
            "refresh_token": existing_payload.get("refresh_token", refresh_token),
        }
        self.save_token(merged_payload)
        return merged_payload

    @staticmethod
    def _normalize_token_payload(token_payload: dict[str, Any]) -> dict[str, Any]:
        """Add durable expiry metadata so later requests can refresh safely."""
        normalized_payload = dict(token_payload)
        expires_in = normalized_payload.get("expires_in")
        if expires_in is not None and "expires_at" not in normalized_payload:
            normalized_payload["expires_at"] = (
                datetime.now(UTC) + timedelta(seconds=int(expires_in))
            ).isoformat()
        return normalized_payload

    @staticmethod
    def _token_expired(token_payload: dict[str, Any]) -> bool:
        """Return whether the persisted token is missing or past its expiry."""
        expires_at = token_payload.get("expires_at")
        if not expires_at:
            return False
        return datetime.fromisoformat(str(expires_at)) <= (
            datetime.now(UTC) + timedelta(seconds=60)
        )

    def _require_oauth_config(self) -> None:
        """Raise a readable error when required OAuth config is absent."""
        missing = []
        if not self.google_drive_client_id:
            missing.append("GOOGLE_CLIENT_ID")
        if not self.google_drive_client_secret:
            missing.append("GOOGLE_CLIENT_SECRET")
        if not self.google_drive_redirect_uri:
            missing.append("GOOGLE_REDIRECT_URI")
        if missing:
            joined = ", ".join(missing)
            raise GoogleDriveAuthError(f"Missing Google Drive OAuth config: {joined}")
