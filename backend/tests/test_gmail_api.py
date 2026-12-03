"""Route tests for ``/gmail/*`` (#72): disabled-by-default, status, callback.

Uses the real FastAPI app with ``monkeypatch`` on ``settings`` and a
temporary token path. The code-exchange test swaps ``app.state.http_client``
for a fake so nothing leaves the process.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

GMAIL_ROUTES = ["/gmail/auth/url", "/gmail/status", "/gmail/auth/callback?code=x"]


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def gmail_enabled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Turn Gmail on with fake OAuth config and an isolated token file."""
    import app.api.gmail as gmail_api

    monkeypatch.setattr(gmail_api.settings, "gmail_enabled", True)
    monkeypatch.setattr(gmail_api.settings, "google_drive_client_id", "cid")
    monkeypatch.setattr(gmail_api.settings, "google_drive_client_secret", "sec")
    monkeypatch.setattr(
        gmail_api.settings,
        "gmail_redirect_uri",
        "http://localhost:8000/gmail/auth/callback",
    )
    monkeypatch.setattr(
        gmail_api.settings, "gmail_token_path", str(tmp_path / "gmail.json")
    )
    return tmp_path / "gmail.json"


@pytest.mark.parametrize("route", GMAIL_ROUTES)
def test_every_gmail_route_404s_when_disabled(client: TestClient, route: str):
    """Default install exposes no Gmail surface at all (GMAIL_ENABLED=false)."""
    import app.api.gmail as gmail_api

    assert gmail_api.settings.gmail_enabled is False  # the shipped default
    assert client.get(route).status_code == 404


def test_status_reports_not_connected_before_auth(client: TestClient, gmail_enabled):
    body = client.get("/gmail/status").json()

    assert body == {
        "connected": False,
        "reason": "not_connected",
        "token_path": str(gmail_enabled),
    }


def test_auth_url_sets_state_cookie_and_requests_readonly_scope(
    client: TestClient, gmail_enabled
):
    resp = client.get("/gmail/auth/url")

    assert resp.status_code == 200
    assert "gmail.readonly" in resp.json()["authorization_url"]
    assert "gmail_auth_state" in resp.cookies


def test_callback_rejects_bad_state(client: TestClient, gmail_enabled):
    client.get("/gmail/auth/url")  # sets the cookie
    resp = client.get("/gmail/auth/callback?code=abc&state=wrong")

    assert resp.status_code == 400


def test_callback_exchanges_code_and_status_turns_connected(
    client: TestClient, gmail_enabled, monkeypatch: pytest.MonkeyPatch
):
    from tests.test_gmail_auth import FakeHttpClient

    fake = FakeHttpClient(
        {"access_token": "t", "refresh_token": "r", "expires_in": 3600}
    )
    monkeypatch.setattr(app.state, "http_client", fake, raising=False)

    state = client.get("/gmail/auth/url").cookies["gmail_auth_state"]
    resp = client.get(f"/gmail/auth/callback?code=abc&state={state}")

    assert resp.status_code == 200
    assert resp.json()["token_saved"] is True
    assert "access_token" not in resp.text  # never returned to the browser
    assert client.get("/gmail/status").json()["connected"] is True


def test_status_surfaces_reauth_required(client: TestClient, gmail_enabled):
    from app.services.gmail_auth import GmailAuthService

    service = GmailAuthService(token_path=gmail_enabled)
    service.save_token({"access_token": "x", "refresh_token": "y", "expires_in": 1})
    service.mark_reauth_required()

    body = client.get("/gmail/status").json()

    assert body["connected"] is False
    assert body["reason"] == "reauth_required"
