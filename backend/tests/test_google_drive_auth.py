"""Tests for Google Drive OAuth and token persistence.

Phase 2.x starts Google Drive support with auth plumbing only. These
tests deliberately avoid Google network calls: they verify URL
construction, local token storage, and callback exchange behavior with a
small fake HTTP client.
"""

import inspect
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest


class FakeGoogleDriveTokenResponse:
    """Minimal HTTP response double for the OAuth token endpoint."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        """Match the httpx response API used by the auth service."""
        return None

    def json(self) -> dict:
        """Return the deterministic token payload for assertions."""
        return self._payload


class FakeGoogleDriveHttpClient:
    """Capture OAuth token-exchange requests without leaving the process."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.requests: list[dict] = []

    async def post(
        self, url: str, data: dict, headers: dict
    ) -> FakeGoogleDriveTokenResponse:
        """Record the outgoing request and return a fake token response."""
        self.requests.append({"url": url, "data": data, "headers": headers})
        return FakeGoogleDriveTokenResponse(self.payload)


def test_google_drive_auth_requires_oauth_config(tmp_path: Path) -> None:
    """Auth URL generation fails clearly until OAuth env vars are configured."""
    from app.services.google_drive_auth import (
        GoogleDriveAuthError,
        GoogleDriveAuthService,
    )

    google_drive_auth = GoogleDriveAuthService(
        google_drive_client_id="",
        google_drive_client_secret="",
        google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
        google_drive_token_path=tmp_path / "google-drive-token.json",
    )

    with pytest.raises(GoogleDriveAuthError, match="GOOGLE_CLIENT_ID"):
        google_drive_auth.build_authorization_url(state="local-dev")


def test_google_drive_auth_builds_authorization_url(tmp_path: Path) -> None:
    """The auth URL includes local redirect config and Drive readonly scope."""
    from app.services.google_drive_auth import (
        GOOGLE_DRIVE_AUTH_SCOPES,
        GOOGLE_DRIVE_AUTH_URL,
        GoogleDriveAuthService,
    )

    google_drive_auth = GoogleDriveAuthService(
        google_drive_client_id="client-123",
        google_drive_client_secret="secret-456",
        google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
        google_drive_token_path=tmp_path / "google-drive-token.json",
    )

    authorization_url = google_drive_auth.build_authorization_url(state="local-dev")

    parsed = urlparse(authorization_url)
    params = parse_qs(parsed.query)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == GOOGLE_DRIVE_AUTH_URL
    assert params["client_id"] == ["client-123"]
    assert params["redirect_uri"] == [
        "http://localhost:8000/google-drive/auth/callback"
    ]
    assert params["scope"] == [" ".join(GOOGLE_DRIVE_AUTH_SCOPES)]
    assert params["response_type"] == ["code"]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    assert params["state"] == ["local-dev"]


def test_google_drive_auth_saves_and_loads_token_payload(tmp_path: Path) -> None:
    """Tokens are persisted locally without requiring a database table."""
    from app.services.google_drive_auth import GoogleDriveAuthService

    token_path = tmp_path / "nested" / "google-drive-token.json"
    google_drive_auth = GoogleDriveAuthService(
        google_drive_client_id="client-123",
        google_drive_client_secret="secret-456",
        google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
        google_drive_token_path=token_path,
    )
    payload = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "expires_in": 3600,
        "token_type": "Bearer",
    }

    google_drive_auth.save_token(payload)

    assert google_drive_auth.has_token() is True
    loaded = google_drive_auth.load_token()

    assert loaded is not None
    assert loaded["access_token"] == "access-token"
    assert loaded["refresh_token"] == "refresh-token"
    assert loaded["expires_in"] == 3600
    assert loaded["token_type"] == "Bearer"
    assert "expires_at" in loaded
    assert token_path.exists()


def test_google_drive_auth_creates_token_file_with_secure_permissions() -> None:
    """Token writes must create the file with 0600 instead of chmodding later."""
    from app.services.google_drive_auth import GoogleDriveAuthService

    source = inspect.getsource(GoogleDriveAuthService.save_token)

    assert "os.open(" in source
    assert "0o600" in source
    assert ".chmod(" not in source


@pytest.mark.asyncio
async def test_google_drive_auth_exchanges_code_and_persists_token(
    tmp_path: Path,
) -> None:
    """The callback exchange posts OAuth fields and saves Google's token JSON."""
    from app.services.google_drive_auth import (
        GOOGLE_DRIVE_TOKEN_URL,
        GoogleDriveAuthService,
    )

    token_path = tmp_path / "google-drive-token.json"
    token_payload = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "expires_in": 3600,
        "token_type": "Bearer",
    }
    http_client = FakeGoogleDriveHttpClient(payload=token_payload)
    google_drive_auth = GoogleDriveAuthService(
        google_drive_client_id="client-123",
        google_drive_client_secret="secret-456",
        google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
        google_drive_token_path=token_path,
    )

    result = await google_drive_auth.exchange_code_for_token(
        code="oauth-code",
        http_client=http_client,
    )

    assert result["access_token"] == token_payload["access_token"]
    assert result["refresh_token"] == token_payload["refresh_token"]
    assert result["expires_in"] == token_payload["expires_in"]
    assert google_drive_auth.load_token() is not None
    assert http_client.requests == [
        {
            "url": GOOGLE_DRIVE_TOKEN_URL,
            "data": {
                "code": "oauth-code",
                "client_id": "client-123",
                "client_secret": "secret-456",
                "redirect_uri": "http://localhost:8000/google-drive/auth/callback",
                "grant_type": "authorization_code",
            },
            "headers": {"Content-Type": "application/x-www-form-urlencoded"},
        }
    ]


@pytest.mark.asyncio
async def test_google_drive_auth_refreshes_expired_tokens(
    tmp_path: Path,
) -> None:
    """Expired saved tokens should be refreshed before connector use."""
    from app.services.google_drive_auth import (
        GOOGLE_DRIVE_TOKEN_URL,
        GoogleDriveAuthService,
    )

    token_path = tmp_path / "google-drive-token.json"
    google_drive_auth = GoogleDriveAuthService(
        google_drive_client_id="client-123",
        google_drive_client_secret="secret-456",
        google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
        google_drive_token_path=token_path,
    )
    google_drive_auth.save_token(
        {
            "access_token": "expired-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
            "expires_at": "2000-01-01T00:00:00+00:00",
            "token_type": "Bearer",
        }
    )
    http_client = FakeGoogleDriveHttpClient(
        payload={
            "access_token": "fresh-token",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
    )

    access_token = await google_drive_auth.get_access_token(http_client)
    saved_token = google_drive_auth.load_token()

    assert access_token == "fresh-token"
    assert saved_token is not None
    assert saved_token["access_token"] == "fresh-token"
    assert saved_token["expires_at"] != "2000-01-01T00:00:00+00:00"
    assert http_client.requests == [
        {
            "url": GOOGLE_DRIVE_TOKEN_URL,
            "data": {
                "client_id": "client-123",
                "client_secret": "secret-456",
                "refresh_token": "refresh-token",
                "grant_type": "refresh_token",
            },
            "headers": {"Content-Type": "application/x-www-form-urlencoded"},
        }
    ]
