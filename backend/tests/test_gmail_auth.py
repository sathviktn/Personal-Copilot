"""Tests for Gmail OAuth and token persistence (#72).

Mirrors ``test_google_drive_auth.py``: no Google network calls anywhere.
URL construction, local token storage, code exchange, refresh, and the
``invalid_grant`` → ``reauth_required`` path are all exercised with a
small fake HTTP client. Phase 3 decision 1 (stay in Google's "Testing"
status) means refresh tokens die weekly, so that path is the one that
matters most in practice.
"""

import json
import os
import stat
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class FakeTokenResponse:
    """Minimal httpx-like response double for the OAuth token endpoint."""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        """Mimic httpx: 4xx/5xx raise ``HTTPStatusError``."""
        import httpx

        if self.status_code >= 400:
            request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )

    def json(self) -> dict:
        return self._payload


class FakeHttpClient:
    """Record token-endpoint POSTs and return a canned response."""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code
        self.requests: list[dict] = []

    async def post(self, url: str, data: dict, headers: dict) -> FakeTokenResponse:
        self.requests.append({"url": url, "data": data, "headers": headers})
        return FakeTokenResponse(self.payload, self.status_code)


def _service(tmp_path: Path):
    from app.services.gmail_auth import GmailAuthService

    return GmailAuthService(
        client_id="client-123",
        client_secret="secret-456",
        redirect_uri="http://localhost:8000/gmail/auth/callback",
        token_path=tmp_path / "gmail-token.json",
    )


def test_authorization_url_requests_exactly_the_readonly_scope(tmp_path: Path):
    """Acceptance criterion: the scope is exactly gmail.readonly, nothing more."""
    url = _service(tmp_path).build_authorization_url(state="abc")
    params = parse_qs(urlparse(url).query)

    assert params["scope"] == [GMAIL_READONLY_SCOPE]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    assert params["redirect_uri"] == ["http://localhost:8000/gmail/auth/callback"]
    assert params["state"] == ["abc"]


def test_missing_oauth_config_raises_readable_error(tmp_path: Path):
    from app.services.gmail_auth import GmailAuthError, GmailAuthService

    service = GmailAuthService(
        client_id="",
        client_secret="",
        redirect_uri="",
        token_path=tmp_path / "t.json",
    )
    with pytest.raises(GmailAuthError, match="GOOGLE_CLIENT_ID"):
        service.build_authorization_url()


def test_token_file_is_separate_from_drive_and_private(tmp_path: Path):
    """Token lands at GMAIL_TOKEN_PATH with 0600, not in the Drive file."""
    service = _service(tmp_path)
    service.save_token({"access_token": "a", "refresh_token": "r", "expires_in": 60})

    path = tmp_path / "gmail-token.json"
    assert path.exists()
    assert not (tmp_path / "google-drive-token.json").exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert "expires_at" in json.loads(path.read_text())


async def test_exchange_code_persists_token(tmp_path: Path):
    from app.services.gmail_auth import GOOGLE_TOKEN_URL

    service = _service(tmp_path)
    client = FakeHttpClient(
        {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600}
    )

    payload = await service.exchange_code_for_token("code-1", client)

    assert payload["access_token"] == "tok"
    assert service.has_token()
    assert client.requests[0]["url"] == GOOGLE_TOKEN_URL
    assert client.requests[0]["data"]["grant_type"] == "authorization_code"
    assert client.requests[0]["data"]["redirect_uri"].endswith("/gmail/auth/callback")


async def test_refresh_before_use_when_expired(tmp_path: Path):
    service = _service(tmp_path)
    service.save_token(
        {
            "access_token": "old",
            "refresh_token": "ref",
            "expires_in": 3600,
            "expires_at": "2000-01-01T00:00:00+00:00",
        }
    )
    client = FakeHttpClient({"access_token": "fresh", "expires_in": 3600})

    token = await service.get_access_token(client)

    assert token == "fresh"
    assert client.requests[0]["data"]["grant_type"] == "refresh_token"
    assert service.load_token()["refresh_token"] == "ref"  # kept across refresh


async def test_invalid_grant_marks_reauth_required_without_raising_http(
    tmp_path: Path,
):
    """Weekly Testing-mode expiry: invalid_grant must become a typed state."""
    from app.services.gmail_auth import GmailReauthRequired

    service = _service(tmp_path)
    service.save_token(
        {
            "access_token": "old",
            "refresh_token": "dead",
            "expires_in": 3600,
            "expires_at": "2000-01-01T00:00:00+00:00",
        }
    )
    client = FakeHttpClient({"error": "invalid_grant"}, status_code=400)

    with pytest.raises(GmailReauthRequired):
        await service.get_access_token(client)

    status = service.status()
    assert status.connected is False
    assert status.reason == "reauth_required"
    # Persisted: a restart must not forget that the token is dead.
    assert service.load_token()["reauth_required"] is True


async def test_reauth_required_short_circuits_later_calls(tmp_path: Path):
    """Once flagged, no network call is attempted until the user reconnects."""
    from app.services.gmail_auth import GmailReauthRequired

    service = _service(tmp_path)
    service.save_token({"access_token": "x", "refresh_token": "y", "expires_in": 1})
    service.mark_reauth_required()
    client = FakeHttpClient({"access_token": "should-not-be-used"})

    with pytest.raises(GmailReauthRequired):
        await service.get_access_token(client)
    assert client.requests == []


async def test_reconnect_clears_reauth_required(tmp_path: Path):
    """A fresh code exchange after reconnecting resets the flag."""
    service = _service(tmp_path)
    service.save_token({"access_token": "x", "refresh_token": "y", "expires_in": 1})
    service.mark_reauth_required()

    await service.exchange_code_for_token(
        "new-code",
        FakeHttpClient({"access_token": "n", "refresh_token": "m", "expires_in": 3600}),
    )

    assert service.status().connected is True
    assert service.status().reason is None


def test_status_when_no_token(tmp_path: Path):
    status = _service(tmp_path).status()

    assert status.connected is False
    assert status.reason == "not_connected"


def test_gmail_client_protocol_is_small_and_documented():
    """The seam #73 (and a future MCP backend) implements: one method."""
    import inspect

    from app.services.gmail_auth import GmailAuthService, GmailCredentialsProvider

    assert callable(getattr(GmailCredentialsProvider, "get_access_token", None))
    assert GmailCredentialsProvider.__doc__
    # #143 widened the one method with a keyword instead of adding a second.
    public = [
        name
        for name, member in vars(GmailCredentialsProvider).items()
        if inspect.isfunction(member) and not name.startswith("_")
    ]
    assert public == ["get_access_token"]
    signature = inspect.signature(GmailCredentialsProvider.get_access_token)
    force = signature.parameters["force_refresh"]
    assert force.kind is inspect.Parameter.KEYWORD_ONLY
    assert force.default is False
    assert GmailCredentialsProvider.get_access_token.__doc__
    assert isinstance(
        GmailAuthService(token_path="/tmp/x.json"), GmailCredentialsProvider
    )


# --- #143: forced refresh after Gmail answers 401 --------------------------


def _unexpired(extra: dict | None = None) -> dict:
    """A cached token Google would still call valid for an hour."""
    return {"access_token": "access-old", "expires_in": 3600, **(extra or {})}


async def test_force_refresh_ignores_an_unexpired_cached_token(tmp_path: Path):
    service = _service(tmp_path)
    service.save_token(_unexpired({"refresh_token": "refresh-abc"}))
    client = FakeHttpClient({"access_token": "access-new", "expires_in": 3600})

    # Default path is unchanged: an unexpired token is reused, no request.
    assert await service.get_access_token(client) == "access-old"
    assert client.requests == []

    token = await service.get_access_token(client, force_refresh=True)

    assert token == "access-new"
    assert len(client.requests) == 1
    assert client.requests[0]["data"]["grant_type"] == "refresh_token"
    saved = service.load_token()
    assert saved["access_token"] == "access-new"
    assert saved["refresh_token"] == "refresh-abc"  # kept across the refresh
    # The stale expiry was replaced, so the next call reuses the new token.
    assert await service.get_access_token(client) == "access-new"
    assert len(client.requests) == 1


async def test_force_refresh_invalid_grant_marks_reauth_required(tmp_path: Path):
    """Revoked at Google while the cached token looked valid (#143)."""
    from app.services.gmail_auth import GmailReauthRequired

    service = _service(tmp_path)
    service.save_token(_unexpired({"refresh_token": "refresh-abc"}))
    client = FakeHttpClient({"error": "invalid_grant"}, status_code=400)

    with pytest.raises(GmailReauthRequired) as raised:
        await service.get_access_token(client, force_refresh=True)

    assert len(client.requests) == 1
    assert service.status().reason == "reauth_required"
    assert service.load_token()["reauth_required"] is True
    assert "access-old" not in str(raised.value)
    assert "refresh-abc" not in str(raised.value)


async def test_force_refresh_without_a_refresh_token_requires_reauth(tmp_path: Path):
    """Google rejected the token and there is nothing to refresh it with."""
    from app.services.gmail_auth import GmailReauthRequired

    service = _service(tmp_path)
    service.save_token(_unexpired())
    client = FakeHttpClient({"access_token": "should-not-be-used"})

    with pytest.raises(GmailReauthRequired):
        await service.get_access_token(client, force_refresh=True)

    assert client.requests == []
    assert service.status().reason == "reauth_required"


async def test_force_refresh_keeps_the_token_usable_on_a_transient_failure(
    tmp_path: Path,
):
    """A 5xx from the token endpoint is not a dead grant: nothing is flagged."""
    import httpx

    service = _service(tmp_path)
    service.save_token(_unexpired({"refresh_token": "refresh-abc"}))
    client = FakeHttpClient({}, status_code=503)

    with pytest.raises(httpx.HTTPStatusError):
        await service.get_access_token(client, force_refresh=True)

    assert service.status().connected is True
    assert service.load_token()["access_token"] == "access-old"


# --- #82: revoke + delete the local token ---------------------------------

GOOGLE_REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
FAKE_REFRESH = "r-abc"
FAKE_ACCESS = "a-abc"


class OfflineHttpClient:
    """An httpx-like client whose every POST fails to connect."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    async def post(self, url: str, data: dict, headers: dict):
        import httpx

        self.requests.append({"url": url, "data": data, "headers": headers})
        raise httpx.ConnectError("offline", request=httpx.Request("POST", url))


async def test_revoke_posts_the_refresh_token_to_google(tmp_path: Path):
    """Revoking the refresh token kills the whole grant (access token too)."""
    service = _service(tmp_path)
    service.save_token({"access_token": FAKE_ACCESS, "refresh_token": FAKE_REFRESH})
    http_client = FakeHttpClient({})

    result = await service.revoke(http_client=http_client)

    assert result.revoked is True
    assert result.error is None
    assert http_client.requests == [
        {
            "url": GOOGLE_REVOKE_ENDPOINT,
            "data": {"token": FAKE_REFRESH},
            "headers": {"Content-Type": "application/x-www-form-urlencoded"},
        }
    ]


async def test_revoke_falls_back_to_the_access_token(tmp_path: Path):
    service = _service(tmp_path)
    service.save_token({"access_token": FAKE_ACCESS})
    http_client = FakeHttpClient({})

    await service.revoke(http_client=http_client)

    assert http_client.requests[0]["data"] == {"token": FAKE_ACCESS}


async def test_revoke_without_a_token_file_makes_no_call(tmp_path: Path):
    http_client = FakeHttpClient({})

    result = await _service(tmp_path).revoke(http_client=http_client)

    assert (result.revoked, result.error) == (False, None)
    assert http_client.requests == []


async def test_revoke_reports_google_rejection_without_raising(tmp_path: Path):
    """A 400 (e.g. token already dead) is reported, never raised, never echoed."""
    service = _service(tmp_path)
    service.save_token({"refresh_token": FAKE_REFRESH})

    result = await service.revoke(
        http_client=FakeHttpClient({"error": "invalid_token"}, status_code=400)
    )

    assert result.revoked is False
    assert result.error == "Google revoke endpoint returned HTTP 400"
    assert FAKE_REFRESH not in result.error


async def test_revoke_reports_offline_without_raising(tmp_path: Path):
    service = _service(tmp_path)
    service.save_token({"refresh_token": FAKE_REFRESH})

    result = await service.revoke(http_client=OfflineHttpClient())

    assert result.revoked is False
    assert result.error == "ConnectError: could not reach Google to revoke"
    assert service.has_token() is True  # revoke never touches the file


def test_delete_token_removes_the_file_and_reports_it(tmp_path: Path):
    service = _service(tmp_path)
    service.save_token({"refresh_token": FAKE_REFRESH})

    assert service.delete_token() is True
    assert service.token_path.exists() is False
    assert service.status().reason == "not_connected"
    assert service.delete_token() is False  # idempotent
