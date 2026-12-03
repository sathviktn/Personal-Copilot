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
    # #73: the status/sync routes talk to the sync service; give them a real
    # one wired to an in-memory store and a scripted connector so no test
    # touches Postgres or Google.
    monkeypatch.setattr(gmail_api, "_sync_service", _fake_sync_service())
    return tmp_path / "gmail.json"


def _fake_sync_service(**state_kwargs):
    from app.connectors.gmail import HistoryPage
    from app.services.gmail_sync import GmailSyncService, SyncState
    from tests.test_gmail_sync import FakeConnector, MemoryStore, _message

    connector = FakeConnector(
        list_ids=["m1"],
        messages={"m1": _message("m1", "900")},
        history=HistoryPage(message_ids=("m1",), history_id="901"),
    )
    store = MemoryStore(SyncState(**state_kwargs))
    service = GmailSyncService(connector=connector, state_store=store)
    service.store = store  # type: ignore[attr-defined]  # test handle
    return service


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
        "sync": {
            "status": "idle",
            "history_id_present": False,
            "last_full_sync_at": None,
            "last_partial_sync_at": None,
            "last_error": None,
        },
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


# --- #73: sync trigger + sync status ---------------------------------------


def test_sync_route_404s_when_disabled(client: TestClient):
    import app.api.gmail as gmail_api

    assert gmail_api.settings.gmail_enabled is False
    assert client.post("/gmail/sync").status_code == 404


def test_sync_trigger_runs_a_sync_in_the_background(
    client: TestClient, gmail_enabled, monkeypatch: pytest.MonkeyPatch
):
    import app.api.gmail as gmail_api

    resp = client.post("/gmail/sync")

    assert resp.status_code == 202
    assert resp.json() == {"status": "started"}
    # The background task runs on the app loop; a second request lets it finish.
    body = client.get("/gmail/status").json()
    assert body["sync"]["status"] == "idle"
    assert body["sync"]["history_id_present"] is True
    assert body["sync"]["last_full_sync_at"] is not None
    assert gmail_api._sync_service.store.state.history_id == "900"


def test_sync_trigger_409s_while_a_sync_is_running(
    client: TestClient, gmail_enabled, monkeypatch: pytest.MonkeyPatch
):
    import app.api.gmail as gmail_api

    class Busy:
        is_syncing = True

        async def run_sync(self):  # pragma: no cover - must not be called
            raise AssertionError("should not start a second sync")

    monkeypatch.setattr(gmail_api, "_sync_service", Busy())

    resp = client.post("/gmail/sync")

    assert resp.status_code == 409


def test_status_reports_last_sync_and_error(
    client: TestClient, gmail_enabled, monkeypatch: pytest.MonkeyPatch
):
    from datetime import UTC, datetime

    import app.api.gmail as gmail_api

    when = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(
        gmail_api,
        "_sync_service",
        _fake_sync_service(
            history_id="500",
            last_partial_sync_at=when,
            status="error",
            last_error="reauth_required",
        ),
    )

    sync = client.get("/gmail/status").json()["sync"]

    assert sync["status"] == "error"
    assert sync["last_error"] == "reauth_required"
    assert sync["history_id_present"] is True
    assert sync["last_partial_sync_at"] == "2026-12-03T09:00:00Z"
    assert sync["last_full_sync_at"] is None


# --- #73: poll loop lifecycle ---------------------------------------------


async def test_lifespan_starts_and_stops_poll_loop_only_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
):
    import asyncio

    import app.api.gmail as gmail_api
    import app.main as main_module

    async def fake_init_db() -> None:
        return None

    monkeypatch.setattr(main_module, "init_db", fake_init_db)
    events: list[str] = []

    class FakeService:
        async def run_forever(self) -> None:
            events.append("loop-started")
            try:
                await asyncio.Event().wait()
            finally:
                events.append("loop-cancelled")

    monkeypatch.setattr(gmail_api, "_get_sync_service", lambda: FakeService())

    # Disabled (the default): nothing starts.
    async with main_module.lifespan(main_module.app):
        await asyncio.sleep(0)
        assert gmail_api._poll_task.is_running() is False
    assert events == []

    monkeypatch.setattr(gmail_api.settings, "gmail_enabled", True)
    async with main_module.lifespan(main_module.app):
        await asyncio.sleep(0)
        assert gmail_api._poll_task.is_running() is True
    await asyncio.sleep(0)
    assert events == ["loop-started", "loop-cancelled"]
    assert gmail_api._poll_task.is_running() is False
