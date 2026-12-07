"""``/health`` surfaces degraded states instead of hiding them (#32).

Two signals that used to be invisible:

* the hybrid-search full-text leg silently falling back to vector-only;
* background jobs (ingest, source sync, watcher, wiki compile) failing,
  which only ever reached a log line or a per-job status string.

Ollama is faked out (no network) and the DB probe is stubbed, so these
tests run without any service.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def health_client(monkeypatch: pytest.MonkeyPatch):
    """TestClient whose /health has fake-healthy Ollama + DB and clean state."""
    import app.api.health as health_api
    from app.core import health_state
    from app.main import app

    async def fake_probe(client):
        return True, "0.23.2"

    async def fake_db() -> bool:
        return True

    monkeypatch.setattr(health_api, "_probe_ollama", fake_probe)
    monkeypatch.setattr(health_api, "_db_healthy", fake_db)
    health_state.reset()
    yield TestClient(app)
    health_state.reset()


def _log_background_failure(logger_name: str, message: str) -> None:
    """Emit an ERROR-with-traceback the way background jobs already do."""
    try:
        raise RuntimeError("embedding server went away")
    except RuntimeError:
        logging.getLogger(logger_name).exception(message)


def test_healthy_defaults(health_client) -> None:
    """No failures yet: hybrid ok, no last error, not degraded."""
    body = health_client.get("/health").json()

    assert body["hybrid_search"] == "ok"
    assert body["hybrid_search_error"] is None
    assert body["last_background_error"] is None
    assert body["degraded"] is False


def test_hybrid_search_disabled_by_config(health_client, monkeypatch) -> None:
    """HYBRID_SEARCH_ENABLED=false reports 'disabled', which is not degraded."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "hybrid_search_enabled", False)
    body = health_client.get("/health").json()

    assert body["hybrid_search"] == "disabled"
    assert body["degraded"] is False


def test_fts_failure_reports_degraded_until_next_success(health_client) -> None:
    """The last full-text leg outcome drives ok/degraded."""
    from app.core import health_state

    health_state.record_hybrid_search(error="ProgrammingError: syntax error")
    body = health_client.get("/health").json()
    assert body["hybrid_search"] == "degraded"
    assert body["hybrid_search_error"] == "ProgrammingError: syntax error"
    assert body["degraded"] is True

    health_state.record_hybrid_search(error=None)
    body = health_client.get("/health").json()
    assert body["hybrid_search"] == "ok"
    assert body["hybrid_search_error"] is None
    assert body["degraded"] is False


@pytest.mark.parametrize(
    "logger_name",
    ["app.api.ingest", "app.api.sources", "app.api.watcher", "app.api.wiki"],
)
def test_background_job_error_is_reported(health_client, logger_name) -> None:
    """Errors logged by background-job modules show up as last_background_error."""
    _log_background_failure(logger_name, "job failed for notes")

    body = health_client.get("/health").json()
    err = body["last_background_error"]

    assert err["source"] == logger_name
    assert "job failed for notes" in err["message"]
    assert "RuntimeError: embedding server went away" in err["message"]
    assert datetime.fromisoformat(err["at"]).tzinfo is not None
    assert body["degraded"] is True


def test_request_path_errors_are_not_background_errors(health_client) -> None:
    """Query-path loggers report through the response or hybrid_search instead."""
    for name in ("app.api.query", "app.services.retrieval"):
        _log_background_failure(name, "request failed")

    assert health_client.get("/health").json()["last_background_error"] is None


def test_warnings_are_not_errors(health_client) -> None:
    """Only ERROR and above count."""
    logging.getLogger("app.api.ingest").warning("slow file")

    assert health_client.get("/health").json()["last_background_error"] is None


def test_old_background_error_is_reported_but_not_degraded(health_client) -> None:
    """An error outside the recent window stays visible but stops the amber dot."""
    from app.core import health_state

    _log_background_failure("app.api.wiki", "wiki compile failed")
    old = datetime.now(timezone.utc) - timedelta(
        seconds=health_state.RECENT_ERROR_SECONDS + 5
    )
    health_state._state.last_error.at = old  # type: ignore[union-attr]

    body = health_client.get("/health").json()

    assert body["last_background_error"]["source"] == "app.api.wiki"
    assert body["degraded"] is False


def test_long_messages_are_truncated(health_client) -> None:
    """A giant exception message can't bloat the 30-second health poll."""
    logging.getLogger("app.api.ingest").error("x" * 5000)

    message = health_client.get("/health").json()["last_background_error"]["message"]
    assert len(message) <= 300


async def test_keyword_leg_records_fts_outcome(monkeypatch) -> None:
    """RetrievalService records the full-text leg's failure and recovery."""
    import app.services.retrieval as retrieval
    from app.core import health_state

    health_state.reset()

    class Boom:
        async def __aenter__(self):
            raise RuntimeError("tsquery rejected")

        async def __aexit__(self, *exc) -> None:
            return None

    class Empty:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            return None

        async def execute(self, stmt):
            class Result:
                def all(self):
                    return []

            return Result()

    service = retrieval.RetrievalService()
    monkeypatch.setattr(retrieval, "AsyncSessionLocal", Boom)
    rows = await service._keyword_rows([0.0] * 768, "alpha beta", 5, None, None)
    assert rows == []
    assert health_state.hybrid_search_status() == (
        "degraded",
        "RuntimeError: tsquery rejected",
    )

    monkeypatch.setattr(retrieval, "AsyncSessionLocal", Empty)
    await service._keyword_rows([0.0] * 768, "alpha beta", 5, None, None)
    assert health_state.hybrid_search_status() == ("ok", None)
    health_state.reset()


@pytest.mark.parametrize("gmail", [False, True])
@pytest.mark.parametrize("drive", [False, True])
def test_health_reports_which_optional_features_are_on(
    health_client, monkeypatch: pytest.MonkeyPatch, gmail: bool, drive: bool
) -> None:
    """``features`` tells the UI what exists, so it never polls a route that
    404s (#256). Flags only: no credentials, paths or ids."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "gmail_enabled", gmail)
    monkeypatch.setattr(settings, "google_drive_enabled", drive)

    body = health_client.get("/health").json()

    assert body["features"] == {"gmail": gmail, "google_drive": drive}
