"""Google Drive OAuth URL generation and local token persistence.

This module is the first Phase 2.x step toward a real Google Drive
connector. It does not list or ingest Drive files yet; it only owns the
OAuth handshake and local token JSON so the future connector can depend
on an explicit, tested credential boundary.

The service accepts all configuration through its constructor. Runtime
callers use values from ``app.core.config.settings`` while tests pass
temporary paths and fake credentials without touching real Google
accounts.
"""

import json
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
    """Build Google OAuth URLs, exchange callback codes, and store tokens."""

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
        self.google_drive_token_path.write_text(
            json.dumps(token_payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        self.google_drive_token_path.chmod(0o600)

    def load_token(self) -> dict[str, Any] | None:
        """Load the local Google OAuth token JSON if it exists."""
        if not self.google_drive_token_path.exists():
            return None
        return json.loads(self.google_drive_token_path.read_text(encoding="utf-8"))

    def has_token(self) -> bool:
        """Return whether a local Google OAuth token file exists."""
        return self.load_token() is not None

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
