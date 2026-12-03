"""Tests for the Gmail sync service and poll loop (#73).

Everything is driven by fakes: a scripted :class:`FakeConnector` in place
of the REST connector, an in-memory state store in place of Postgres,
and an injected clock/sleep so throttling and backoff are asserted on
recorded delays rather than real waiting. No Google call is possible
here. The DB-backed state store has its own test at the bottom (skips
without Postgres).

Acceptance criteria covered (issue #73):

* full sync lists + gets within the lookback window and stores the
  newest message's ``historyId``;
* partial sync pages history and advances the cursor;
* a stale cursor (404) falls back to a bounded full sync;
* 403 rate limits back off with increasing delays;
* ≤ ``GMAIL_MAX_GETS_PER_MINUTE`` ``messages.get`` calls in any minute;
* the cursor does **not** advance when the processor raises;
* no body text reaches the state store (only ids / cursor / status);
* ``GmailReauthRequired`` pauses the loop (status ``reauth_required``)
  and the loop resumes after the user reconnects.

Issue #143 adds: a 401 from Gmail (grant revoked while the cached access
token still looked valid) triggers exactly one forced refresh per sync;
success → one retry, ``invalid_grant`` → ``reauth_required``, a second 401
→ an ordinary error. Request counts are asserted so a retry loop cannot
hide.

Issue #141 adds: while no account is linked (no token file) a sync is a
no-op — no state write, no connector call — so a never-connected install
shows no failure and ``gmail_sync_state`` stays empty after a purge.
"""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import httpx
import pytest

from app.connectors.gmail import (
    GmailHistoryExpired,
    GmailMessage,
    GmailRateLimited,
    GmailUnauthorized,
    HistoryPage,
)
from app.services.gmail_auth import GmailReauthRequired
from app.services.gmail_sync import (
    NOT_CONNECTED,
    REAUTH_REQUIRED,
    CountingProcessor,
    GmailSyncBusy,
    GmailSyncService,
    SyncState,
)

BODY = "Your bill of $182.40 is due 17 March. SECRET-BODY-MARKER"


def _message(message_id: str, history_id: str = "500") -> GmailMessage:
    return GmailMessage(
        id=message_id,
        thread_id=f"t-{message_id}",
        history_id=history_id,
        sender="Fictional Energy <bills@example.test>",
        subject="Bill",
        received_at=datetime(2026, 12, 1, tzinfo=UTC),
        label_ids=("INBOX",),
        body_text=BODY,
    )


class FakeClock:
    """Monotonic clock that only moves when the fake ``sleep`` is awaited."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


@dataclass
class FakeConnector:
    """Scripted ``GmailConnector``: canned list/history answers, per-id gets."""

    list_ids: list[str] = field(default_factory=list)
    messages: dict[str, GmailMessage] = field(default_factory=dict)
    history: HistoryPage | Exception | None = None
    # Exceptions to raise (in order) before a get for that id succeeds.
    get_failures: dict[str, list[Exception]] = field(default_factory=dict)
    clock: FakeClock | None = None
    list_queries: list[str] = field(default_factory=list)
    history_starts: list[str] = field(default_factory=list)
    gets: list[tuple[float, str]] = field(default_factory=list)
    refreshes: int = 0  # forced credential refreshes requested (#143)
    refresh_error: Exception | None = None

    async def refresh_credentials(self) -> None:
        self.refreshes += 1
        if self.refresh_error is not None:
            raise self.refresh_error

    async def list_message_ids(self, query: str) -> list[str]:
        self.list_queries.append(query)
        return list(self.list_ids)

    async def get_message(self, message_id: str) -> GmailMessage:
        self.gets.append((self.clock() if self.clock else 0.0, message_id))
        pending = self.get_failures.get(message_id)
        if pending:
            raise pending.pop(0)
        return self.messages[message_id]

    async def list_added_message_ids(self, start_history_id: str) -> HistoryPage:
        self.history_starts.append(start_history_id)
        # A scripted exception is raised on every call; fail fast instead of
        # hanging the suite if the service ever retried without bound.
        assert len(self.history_starts) < 50, "connector called in a retry loop"
        if isinstance(self.history, Exception):
            raise self.history
        assert self.history is not None
        return self.history


class MemoryStore:
    """In-memory ``SyncStateStore``; records every saved snapshot."""

    def __init__(self, state: SyncState | None = None) -> None:
        self.state = state or SyncState()
        self.saved: list[SyncState] = []

    async def load(self) -> SyncState:
        return replace(self.state)

    async def save(self, state: SyncState) -> None:
        self.state = replace(state)
        self.saved.append(replace(state))


def _service(
    connector: FakeConnector,
    store: MemoryStore,
    processor=None,
    *,
    clock: FakeClock | None = None,
    max_gets_per_minute: int = 90,
    lookback_days: int = 60,
    poll_interval_seconds: float = 900.0,
    account_linked=None,
) -> GmailSyncService:
    clock = clock or FakeClock()
    connector.clock = connector.clock or clock
    return GmailSyncService(
        connector=connector,
        state_store=store,
        processor=processor,
        account_linked=account_linked,
        lookback_days=lookback_days,
        max_gets_per_minute=max_gets_per_minute,
        poll_interval_seconds=poll_interval_seconds,
        clock=clock,
        sleep=clock.sleep,
        now=lambda: datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        jitter=lambda: 0.5,
    )


# --- full sync -----------------------------------------------------------


async def test_full_sync_lists_within_lookback_and_stores_newest_history_id():
    connector = FakeConnector(
        list_ids=["new", "old"],
        messages={"new": _message("new", "900"), "old": _message("old", "100")},
    )
    store = MemoryStore()
    processor = CountingProcessor()

    result = await _service(connector, store, processor, lookback_days=60).run_sync()

    assert connector.list_queries == ["newer_than:60d"]
    assert [m for _, m in connector.gets] == ["new", "old"]
    assert processor.processed == 2
    assert result.kind == "full"
    assert result.fetched == 2
    assert result.error is None
    # Google's sync guide: store the historyId of the most recent message
    # (the first one messages.list returns).
    assert store.state.history_id == "900"
    assert store.state.status == "idle"
    assert store.state.last_error is None
    assert store.state.last_full_sync_at == datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    assert store.state.last_partial_sync_at is None


async def test_full_sync_with_empty_window_leaves_cursor_unset():
    connector = FakeConnector(list_ids=[])
    store = MemoryStore()

    result = await _service(connector, store).run_sync()

    assert result.kind == "full" and result.fetched == 0
    assert store.state.history_id is None
    assert store.state.status == "idle"


async def test_processor_receives_decoded_text_but_store_never_sees_it():
    connector = FakeConnector(list_ids=["m1"], messages={"m1": _message("m1")})
    store = MemoryStore()
    seen: list[GmailMessage] = []

    async def processor(message: GmailMessage) -> None:
        seen.append(message)

    await _service(connector, store, processor).run_sync()

    assert seen[0].body_text == BODY
    assert seen[0].id == "m1"
    for snapshot in store.saved:
        assert "SECRET-BODY-MARKER" not in repr(snapshot)
        assert "Fictional Energy" not in repr(snapshot)


# --- partial sync --------------------------------------------------------


async def test_partial_sync_pages_history_and_advances_cursor():
    connector = FakeConnector(
        history=HistoryPage(message_ids=("n1", "n2"), history_id="650"),
        messages={"n1": _message("n1", "601"), "n2": _message("n2", "640")},
    )
    store = MemoryStore(SyncState(history_id="500"))
    processor = CountingProcessor()

    result = await _service(connector, store, processor).run_sync()

    assert connector.history_starts == ["500"]
    assert connector.list_queries == []  # no full sync happened
    assert processor.processed == 2
    assert result.kind == "partial" and result.fetched == 2
    assert store.state.history_id == "650"
    assert store.state.last_partial_sync_at is not None
    assert store.state.last_full_sync_at is None


async def test_partial_sync_with_no_new_messages_still_moves_cursor():
    connector = FakeConnector(history=HistoryPage(message_ids=(), history_id="700"))
    store = MemoryStore(SyncState(history_id="500"))

    result = await _service(connector, store).run_sync()

    assert result.fetched == 0
    assert store.state.history_id == "700"


async def test_stale_history_id_404_falls_back_to_full_sync():
    connector = FakeConnector(
        history=GmailHistoryExpired("gone"),
        list_ids=["a"],
        messages={"a": _message("a", "9000")},
    )
    store = MemoryStore(SyncState(history_id="1"))

    result = await _service(connector, store, lookback_days=60).run_sync()

    assert connector.history_starts == ["1"]
    assert connector.list_queries == ["newer_than:60d"]
    assert result.kind == "full"
    assert store.state.history_id == "9000"
    assert store.state.status == "idle"


async def test_message_deleted_between_history_and_get_is_skipped():
    """A 404 on messages.get (spam purged, draft discarded) is not fatal."""
    request = httpx.Request("GET", "https://gmail.googleapis.com/x")
    gone = httpx.HTTPStatusError(
        "404", request=request, response=httpx.Response(404, request=request)
    )
    connector = FakeConnector(
        history=HistoryPage(message_ids=("gone", "ok"), history_id="800"),
        messages={"ok": _message("ok")},
        get_failures={"gone": [gone]},
    )
    store = MemoryStore(SyncState(history_id="500"))
    processor = CountingProcessor()

    result = await _service(connector, store, processor).run_sync()

    assert processor.processed == 1
    assert result.fetched == 1
    assert store.state.history_id == "800"


# --- cursor safety -------------------------------------------------------


async def test_cursor_not_advanced_when_processor_raises():
    connector = FakeConnector(
        history=HistoryPage(message_ids=("n1", "n2"), history_id="650"),
        messages={"n1": _message("n1"), "n2": _message("n2")},
    )
    store = MemoryStore(SyncState(history_id="500"))
    calls: list[str] = []

    async def flaky(message: GmailMessage) -> None:
        calls.append(message.id)
        if message.id == "n2":
            raise RuntimeError("ollama down " + message.body_text)

    result = await _service(connector, store, flaky).run_sync()

    assert calls == ["n1", "n2"]
    assert result.error is not None
    assert store.state.history_id == "500"  # unchanged
    assert store.state.status == "error"
    assert store.state.last_error is not None
    assert "n2" in store.state.last_error
    assert "RuntimeError" in store.state.last_error
    # The processor's message text is NOT copied into the DB row: it could
    # contain email content.
    assert "SECRET-BODY-MARKER" not in store.state.last_error
    assert "ollama down" not in store.state.last_error


async def test_connector_failure_marks_error_and_keeps_cursor():
    request = httpx.Request("GET", "https://gmail.googleapis.com/x")
    boom = httpx.HTTPStatusError(
        "500", request=request, response=httpx.Response(500, request=request)
    )
    connector = FakeConnector(history=boom)
    store = MemoryStore(SyncState(history_id="500"))

    result = await _service(connector, store).run_sync()

    assert result.error is not None
    assert store.state.history_id == "500"
    assert store.state.status == "error"
    assert "500" in (store.state.last_error or "")


async def test_status_is_syncing_while_running_then_idle():
    connector = FakeConnector(list_ids=["m1"], messages={"m1": _message("m1")})
    store = MemoryStore()
    seen_status: list[str] = []
    service = _service(connector, store)

    async def processor(message: GmailMessage) -> None:
        seen_status.append(store.state.status)
        seen_status.append("busy" if service.is_syncing else "free")

    service._processor = processor  # type: ignore[attr-defined]
    await service.run_sync()

    assert seen_status == ["syncing", "busy"]
    assert store.state.status == "idle"
    assert service.is_syncing is False


async def test_concurrent_run_sync_raises_busy():
    connector = FakeConnector(list_ids=["m1"], messages={"m1": _message("m1")})
    store = MemoryStore()
    service = _service(connector, store)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(message: GmailMessage) -> None:
        started.set()
        await release.wait()

    service._processor = slow  # type: ignore[attr-defined]
    first = asyncio.create_task(service.run_sync())
    await started.wait()
    with pytest.raises(GmailSyncBusy):
        await service.run_sync()
    release.set()
    await first


# --- throttle + backoff --------------------------------------------------


async def test_throttle_enforces_max_gets_per_minute():
    ids = [f"m{i}" for i in range(200)]
    clock = FakeClock()
    connector = FakeConnector(
        list_ids=ids, messages={i: _message(i) for i in ids}, clock=clock
    )
    store = MemoryStore()

    await _service(connector, store, clock=clock, max_gets_per_minute=90).run_sync()

    assert len(connector.gets) == 200
    times = [t for t, _ in connector.gets]
    for i, start in enumerate(times):
        in_window = [t for t in times[i:] if t - start < 60.0]
        assert len(in_window) <= 90, f"{len(in_window)} gets within 60 s of #{i}"
    # 200 gets at 90/min needs at least two waits.
    assert len(clock.sleeps) >= 2
    assert all(0 < s <= 60 for s in clock.sleeps)


async def test_small_batch_is_not_throttled():
    clock = FakeClock()
    ids = [f"m{i}" for i in range(10)]
    connector = FakeConnector(
        list_ids=ids, messages={i: _message(i) for i in ids}, clock=clock
    )

    await _service(connector, MemoryStore(), clock=clock).run_sync()

    assert clock.sleeps == []


async def test_rate_limit_403_backs_off_with_increasing_delays():
    clock = FakeClock()
    connector = FakeConnector(
        list_ids=["m1"],
        messages={"m1": _message("m1")},
        get_failures={"m1": [GmailRateLimited("403")] * 3},
        clock=clock,
    )
    store = MemoryStore()
    processor = CountingProcessor()

    result = await _service(connector, store, processor, clock=clock).run_sync()

    assert result.error is None
    assert processor.processed == 1
    assert len(connector.gets) == 4  # 3 failures + 1 success
    # Exponential: 2^n + jitter(0.5) → 2.5, 4.5, 8.5
    assert clock.sleeps == [2.5, 4.5, 8.5]


async def test_rate_limit_gives_up_after_max_retries():
    clock = FakeClock()
    connector = FakeConnector(
        list_ids=["m1"],
        messages={"m1": _message("m1")},
        get_failures={"m1": [GmailRateLimited("403")] * 20},
        clock=clock,
    )
    store = MemoryStore()

    result = await _service(connector, store, clock=clock).run_sync()

    assert result.error is not None
    assert store.state.status == "error"
    assert "GmailRateLimited" in (store.state.last_error or "")
    assert store.state.history_id is None
    # Delays grow, and are capped at the maximum backoff.
    assert clock.sleeps == sorted(clock.sleeps)
    assert max(clock.sleeps) <= 64.5


# --- re-auth pause / resume ----------------------------------------------


async def test_reauth_required_pauses_without_crashing():
    connector = FakeConnector(history=GmailReauthRequired("reconnect"))
    store = MemoryStore(SyncState(history_id="500"))

    result = await _service(connector, store).run_sync()

    assert result.error == REAUTH_REQUIRED
    assert store.state.status == "error"
    assert store.state.last_error == REAUTH_REQUIRED
    assert store.state.history_id == "500"


async def test_poll_loop_pauses_on_reauth_and_resumes_after_reconnect():
    """Run the loop three ticks: reauth → still reauth → reconnected."""
    clock = FakeClock()
    connector = FakeConnector(
        history=GmailReauthRequired("reconnect"),
        messages={"n1": _message("n1")},
        clock=clock,
    )
    store = MemoryStore(SyncState(history_id="500"))
    processor = CountingProcessor()
    service = _service(
        connector, store, processor, clock=clock, poll_interval_seconds=900
    )
    ticks = 0

    async def sleep(seconds: float) -> None:
        nonlocal ticks
        ticks += 1
        clock.sleeps.append(seconds)
        if ticks == 2:  # user reconnects while the loop is paused
            connector.history = HistoryPage(message_ids=("n1",), history_id="777")
        if ticks == 3:
            raise asyncio.CancelledError  # shut the loop down
        await asyncio.sleep(0)

    service._sleep = sleep  # type: ignore[attr-defined]

    with pytest.raises(asyncio.CancelledError):
        await service.run_forever()

    assert clock.sleeps == [900, 900, 900]  # every tick waits the poll interval
    assert processor.processed == 1
    assert store.state.history_id == "777"
    assert store.state.status == "idle"
    assert store.state.last_error is None


async def test_poll_loop_survives_unexpected_errors_and_busy():
    connector = FakeConnector(history=RuntimeError("boom"))
    store = MemoryStore(SyncState(history_id="500"))
    service = _service(connector, store)
    calls = 0

    async def sleep(seconds: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            connector.history = HistoryPage(message_ids=(), history_id="501")
        if calls == 2:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    service._sleep = sleep  # type: ignore[attr-defined]
    with pytest.raises(asyncio.CancelledError):
        await service.run_forever()

    assert store.state.history_id == "501"
    assert store.state.status == "idle"


async def test_loop_resumes_after_real_token_reconnect(tmp_path):
    """End-to-end through the real auth service + REST connector (fake HTTP).

    Token file flagged ``reauth_required`` → sync pauses. The user's
    ``exchange_code_for_token`` clears the flag → the next sync proceeds.
    """
    from app.connectors.gmail import GmailRestConnector
    from app.services.gmail_auth import GmailAuthService
    from tests.test_gmail_connector import FakeHttpClient, FakeResponse

    class FakeHttp(FakeHttpClient):
        async def post(self, url, data, headers):
            return FakeResponse(
                200, {"access_token": "fresh", "refresh_token": "r", "expires_in": 3600}
            )

    http = FakeHttp()
    http.add("/history", FakeResponse(200, {"historyId": "123"}))
    auth = GmailAuthService(
        client_id="cid", client_secret="sec", token_path=tmp_path / "t.json"
    )
    auth.save_token({"access_token": "dead", "refresh_token": "r"})
    auth.mark_reauth_required()
    store = MemoryStore(SyncState(history_id="100"))
    service = GmailSyncService(
        connector=GmailRestConnector(credentials=auth, http_client=http),
        state_store=store,
    )

    first = await service.run_sync()
    assert first.error == REAUTH_REQUIRED
    assert http.requests == []  # never hit Gmail with a dead token

    await auth.exchange_code_for_token("code", http)
    second = await service.run_sync()

    assert second.error is None
    assert store.state.history_id == "123"
    assert http.requests[0]["headers"]["Authorization"] == "Bearer fresh"


# --- 401 → one forced refresh per sync (#143) -----------------------------


async def test_unauthorized_forces_one_refresh_then_gives_up():
    """Unit level: a connector that always answers 401 is asked twice, not forever."""
    connector = FakeConnector(history=GmailUnauthorized("HTTP 401"))
    store = MemoryStore(SyncState(history_id="500"))

    result = await _service(connector, store).run_sync()

    assert connector.refreshes == 1
    assert connector.history_starts == ["500", "500"]  # original + one retry
    assert result.error is not None and result.error != REAUTH_REQUIRED
    assert store.state.status == "error"
    assert "GmailUnauthorized" in (store.state.last_error or "")
    assert store.state.history_id == "500"


async def test_unauthorized_refresh_that_needs_reauth_pauses_the_sync():
    connector = FakeConnector(
        history=GmailUnauthorized("HTTP 401"),
        refresh_error=GmailReauthRequired("reconnect"),
    )
    store = MemoryStore(SyncState(history_id="500"))

    result = await _service(connector, store).run_sync()

    assert connector.refreshes == 1
    assert connector.history_starts == ["500"]  # no retry after a dead grant
    assert result.error == REAUTH_REQUIRED
    assert store.state.last_error == REAUTH_REQUIRED


class FakeGoogle:
    """Fake Gmail API (GET) + fake OAuth token endpoint (POST), both scripted.

    Wraps the connector tests' ``FakeHttpClient`` for GETs and adds a queue
    of token-endpoint answers, recording every request so the tests can
    assert exact counts.
    """

    def __init__(self) -> None:
        from tests.test_gmail_connector import FakeHttpClient

        self._gmail = FakeHttpClient()
        self.add = self._gmail.add
        self.get = self._gmail.get
        self.gets = self._gmail.requests
        self.posts: list[dict] = []
        self.refresh_answers: list = []

    async def post(self, url: str, data: dict, headers: dict):
        self.posts.append({"url": url, "data": data})
        return self.refresh_answers.pop(0)

    def bearers(self) -> list[str]:
        return [request["headers"]["Authorization"] for request in self.gets]


def _revocable_stack(tmp_path, history_id: str = "100"):
    """Real auth + REST connector over :class:`FakeGoogle`, unexpired token saved."""
    google = FakeGoogle()
    store = MemoryStore(SyncState(history_id=history_id))
    auth, service = _real_auth_service(tmp_path, google, store)
    auth.save_token(
        {
            "access_token": "access-old",
            "refresh_token": "refresh-abc",
            "expires_in": 3600,  # not expired: only a 401 can reveal a revoke
        }
    )
    return google, store, auth, service


def _refresh_ok():
    from tests.test_gmail_connector import FakeResponse

    return FakeResponse(200, {"access_token": "access-new", "expires_in": 3600})


def _unauthorized():
    from tests.test_gmail_connector import FakeResponse

    return FakeResponse(401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}})


def _assert_no_credentials_leaked(*texts: str) -> None:
    for text in texts:
        for value in ("access-old", "access-new", "refresh-abc"):
            assert value not in text


async def test_401_with_unexpired_token_refreshes_once_and_retries(tmp_path, caplog):
    from tests.test_gmail_connector import FakeResponse

    caplog.set_level("DEBUG")
    google, store, auth, service = _revocable_stack(tmp_path)
    google.add("/history", _unauthorized(), FakeResponse(200, {"historyId": "123"}))
    google.refresh_answers = [_refresh_ok()]

    result = await service.run_sync()

    assert result.error is None
    assert store.state.history_id == "123"
    assert store.state.status == "idle"
    assert len(google.posts) == 1  # exactly one forced refresh
    assert google.posts[0]["data"]["grant_type"] == "refresh_token"
    assert google.bearers() == ["Bearer access-old", "Bearer access-new"]
    assert auth.status().connected is True
    _assert_no_credentials_leaked(caplog.text, repr(store.saved))


async def test_401_then_invalid_grant_becomes_reauth_required(tmp_path, caplog):
    """Acceptance (#143): the card can now show Reconnect Gmail."""
    from tests.test_gmail_connector import FakeResponse

    caplog.set_level("DEBUG")
    google, store, auth, service = _revocable_stack(tmp_path)
    google.add("/history", _unauthorized())
    google.refresh_answers = [FakeResponse(400, {"error": "invalid_grant"})]

    result = await service.run_sync()

    assert result.error == REAUTH_REQUIRED
    assert store.state.status == "error"
    assert store.state.last_error == REAUTH_REQUIRED
    assert store.state.history_id == "100"  # cursor untouched
    assert auth.status().reason == "reauth_required"  # persisted in the token file
    assert len(google.posts) == 1
    assert len(google.gets) == 1  # the dead token is never retried
    _assert_no_credentials_leaked(caplog.text, repr(store.saved))

    # The next poll short-circuits on the flag: no network at all.
    again = await service.run_sync()

    assert again.error == REAUTH_REQUIRED
    assert (len(google.posts), len(google.gets)) == (1, 1)


async def test_second_401_after_a_successful_refresh_is_an_ordinary_error(
    tmp_path, caplog
):
    caplog.set_level("DEBUG")
    google, store, auth, service = _revocable_stack(tmp_path)
    google.add("/history", _unauthorized(), _unauthorized(), _unauthorized())
    google.refresh_answers = [_refresh_ok(), _refresh_ok()]

    result = await service.run_sync()

    assert result.error is not None and result.error != REAUTH_REQUIRED
    assert store.state.status == "error"
    assert "401" in (store.state.last_error or "")
    assert len(google.posts) == 1  # no second refresh
    assert len(google.gets) == 2  # original + exactly one retry: no loop
    assert auth.status().connected is True  # a working grant is not flagged
    _assert_no_credentials_leaked(
        caplog.text, repr(store.saved), store.state.last_error or ""
    )


async def test_only_one_forced_refresh_per_sync_across_different_calls(tmp_path):
    """history.list recovers after the refresh; a later 401 does not refresh again."""
    from tests.test_gmail_connector import FakeResponse

    google, store, _auth, service = _revocable_stack(tmp_path)
    added = {"history": [{"messagesAdded": [{"message": {"id": "m1"}}]}]}
    google.add(
        "/history", _unauthorized(), FakeResponse(200, {**added, "historyId": "200"})
    )
    google.add("/messages/m1", _unauthorized(), _unauthorized())
    google.refresh_answers = [_refresh_ok(), _refresh_ok()]

    result = await service.run_sync()

    assert result.error is not None and "401" in result.error
    assert len(google.posts) == 1
    assert len(google.gets) == 3  # history, history retry, one messages.get
    assert store.state.history_id == "100"  # cursor did not advance


async def test_forced_refresh_allowance_resets_for_the_next_sync(tmp_path):
    from tests.test_gmail_connector import FakeResponse

    google, store, _auth, service = _revocable_stack(tmp_path)
    google.add(
        "/history",
        _unauthorized(),
        FakeResponse(200, {"historyId": "200"}),
        _unauthorized(),
        FakeResponse(200, {"historyId": "300"}),
    )
    google.refresh_answers = [_refresh_ok(), _refresh_ok()]

    first = await service.run_sync()
    second = await service.run_sync()

    assert (first.error, second.error) == (None, None)
    assert len(google.posts) == 2  # one per sync, never two in one
    assert len(google.gets) == 4
    assert store.state.history_id == "300"


# --- not connected: a sync is a no-op (#141) ------------------------------


async def test_sync_without_an_account_writes_no_state_and_calls_nothing():
    """Never connected: no "syncing"/"error" row, no Gmail call, no raise."""
    connector = FakeConnector(list_ids=["m1"], messages={"m1": _message("m1")})
    store = MemoryStore()
    service = _service(connector, store, account_linked=lambda: False)

    result = await service.run_sync()

    assert result.error == NOT_CONNECTED
    assert result.fetched == 0
    assert store.saved == []  # the state row is never touched
    assert connector.list_queries == []
    assert connector.history_starts == []
    assert connector.gets == []
    assert service.is_syncing is False


async def test_poll_loop_skips_until_an_account_is_linked():
    """Two idle ticks write nothing; the tick after connecting syncs normally."""
    clock = FakeClock()
    connector = FakeConnector(
        list_ids=["m1"], messages={"m1": _message("m1", "900")}, clock=clock
    )
    store = MemoryStore()
    linked = False
    service = _service(connector, store, clock=clock, account_linked=lambda: linked)
    saved_per_tick: list[int] = []

    async def sleep(seconds: float) -> None:
        nonlocal linked
        saved_per_tick.append(len(store.saved))
        if len(saved_per_tick) == 2:
            linked = True  # the user finishes OAuth between polls
        if len(saved_per_tick) == 3:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    service._sleep = sleep  # type: ignore[attr-defined]
    with pytest.raises(asyncio.CancelledError):
        await service.run_forever()

    assert saved_per_tick[:2] == [0, 0]  # nothing written while not connected
    assert connector.list_queries == ["newer_than:60d"]  # exactly one real sync
    assert store.state.history_id == "900"
    assert store.state.status == "idle"
    assert store.state.last_error is None


def _real_auth_service(tmp_path, http, store):
    """Real auth service + REST connector over fake HTTP, wired like the app."""
    from app.connectors.gmail import GmailRestConnector
    from app.services.gmail_auth import GmailAuthService

    auth = GmailAuthService(
        client_id="cid", client_secret="sec", token_path=tmp_path / "t.json"
    )
    service = GmailSyncService(
        connector=GmailRestConnector(credentials=auth, http_client=http),
        state_store=store,
        account_linked=auth.has_token,
    )
    return auth, service


async def test_no_token_file_means_no_network_call_and_no_state(tmp_path):
    """Through the real auth service: the missing token file is the gate."""
    from tests.test_gmail_connector import FakeHttpClient, FakeResponse

    http = FakeHttpClient()
    http.add("/messages", FakeResponse(200, {"messages": []}))
    store = MemoryStore()
    auth, service = _real_auth_service(tmp_path, http, store)

    result = await service.run_sync()

    assert result.error == NOT_CONNECTED
    assert http.requests == []
    assert store.saved == []

    # Once a token exists, behaviour is exactly what it was before #141.
    auth.save_token({"access_token": "access-abc", "refresh_token": "refresh-abc"})
    connected = await service.run_sync()

    assert connected.error is None
    assert connected.kind == "full"
    assert len(http.requests) == 1
    assert store.state.status == "idle"
    assert store.state.last_full_sync_at is not None


async def test_reauth_required_still_records_a_row_when_account_is_linked(tmp_path):
    """A dead token is a real state the card needs: the row is still written."""
    from tests.test_gmail_connector import FakeHttpClient

    http = FakeHttpClient()
    store = MemoryStore(SyncState(history_id="100"))
    auth, service = _real_auth_service(tmp_path, http, store)
    auth.save_token({"access_token": "access-abc", "refresh_token": "refresh-abc"})
    auth.mark_reauth_required()

    result = await service.run_sync()

    assert result.error == REAUTH_REQUIRED
    assert store.state.status == "error"
    assert store.state.last_error == REAUTH_REQUIRED
    assert http.requests == []


async def test_purged_table_stays_empty_across_a_fresh_start_until_connected(
    require_db, tmp_path
):
    """ADR-009: after the purge a restarted poll loop re-creates no row (#141)."""
    from app.core.database import AsyncSessionLocal
    from app.models.gmail_sync_state import GmailSyncStateRecord
    from app.services.gmail_data import purge_gmail_data
    from app.services.gmail_sync import PostgresSyncStateStore
    from tests.test_gmail_connector import FakeHttpClient, FakeResponse
    from tests.test_gmail_data import count

    store = PostgresSyncStateStore(AsyncSessionLocal)
    await store.save(SyncState(history_id="42", status="idle"))  # pre-purge row
    await purge_gmail_data(AsyncSessionLocal)
    try:
        # "Restart": a brand-new service over the same database, no token file.
        http = FakeHttpClient()
        http.add("/messages", FakeResponse(200, {"messages": []}))
        auth, service = _real_auth_service(tmp_path, http, store)
        ticks = 0

        async def sleep(seconds: float) -> None:
            nonlocal ticks
            ticks += 1
            if ticks == 2:
                raise asyncio.CancelledError

        service._sleep = sleep  # type: ignore[attr-defined]
        with pytest.raises(asyncio.CancelledError):
            await service.run_forever()

        assert ticks == 2  # two polls ran
        assert await count(AsyncSessionLocal, GmailSyncStateRecord) == 0
        assert http.requests == []

        # Reconnect: the next sync creates the singleton row again.
        auth.save_token({"access_token": "access-abc", "refresh_token": "refresh-abc"})
        result = await service.run_sync()

        assert result.error is None
        assert await count(AsyncSessionLocal, GmailSyncStateRecord) == 1
    finally:
        await purge_gmail_data(AsyncSessionLocal)


# --- default processor + Postgres store ----------------------------------


async def test_counting_processor_is_a_noop_that_counts():
    processor = CountingProcessor()
    await processor(_message("a"))
    await processor(_message("b"))
    assert processor.processed == 2


async def test_postgres_state_store_round_trips(require_db):
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal
    from app.models.gmail_sync_state import GmailSyncStateRecord
    from app.services.gmail_sync import PostgresSyncStateStore

    async with AsyncSessionLocal() as session, session.begin():
        await session.execute(delete(GmailSyncStateRecord))
    store = PostgresSyncStateStore(AsyncSessionLocal)

    assert await store.load() == SyncState()  # no row yet → defaults

    when = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    await store.save(
        SyncState(
            history_id="42", last_full_sync_at=when, status="error", last_error="x"
        )
    )
    await store.save(SyncState(history_id="43", last_full_sync_at=when, status="idle"))

    loaded = await store.load()
    assert loaded == SyncState(history_id="43", last_full_sync_at=when, status="idle")
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(GmailSyncStateRecord.__table__.select())).all()
    assert len(rows) == 1 and rows[0].id == 1
