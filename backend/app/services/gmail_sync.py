"""Gmail sync: bounded full sync, history-based partial sync, poll loop (#73).

Implements §2 of ``docs/proactive-assistant.md`` on top of the
:class:`~app.connectors.gmail.GmailConnector` seam:

* **Full sync** (no cursor yet, or the cursor expired): ``messages.list``
  bounded to ``newer_than:<GMAIL_INITIAL_LOOKBACK_DAYS>d``, then one
  ``messages.get`` per id, newest first. The cursor stored afterwards is
  the ``historyId`` of the newest message, exactly as Google's sync guide
  prescribes.
* **Partial sync** (every poll): ``history.list`` from the stored cursor,
  ``messages.get`` for each added id, then store the cursor the history
  walk returned. A 404 (:class:`GmailHistoryExpired`) falls back to the
  bounded full sync; downstream dedupe makes re-seen mail harmless.

Load-bearing decisions:

* **The cursor only moves after the processor succeeded for every new
  message.** If the local LLM is down half-way through, the next poll
  re-fetches the same window instead of silently skipping mail.
* **Nothing about a message is persisted here.** Each
  :class:`~app.connectors.gmail.GmailMessage` (with its decoded body) is
  handed to the processor and dropped. The only state written is the
  cursor, timestamps, a status word and an error string that is built
  from exception *types* and message *ids*, never from message text.
* **Quota.** ``messages.get format=full`` costs 60 units of the
  6,000/user/minute budget, so gets are throttled to
  ``GMAIL_MAX_GETS_PER_MINUTE`` (default 90 → 5,400 units) by a sliding
  window; a 403 rate-limit / 429 answer is retried with the exponential
  backoff Google documents, ``min(2^n + jitter, 64)`` seconds.
* **Re-auth is a pause, not a crash.** :class:`GmailReauthRequired` from
  the #72 provider marks the state ``error`` / ``reauth_required`` and
  the poll loop simply tries again next interval; once the user
  reconnects (token exchange clears the flag) the loop resumes on its own.
* **A 401 gets exactly one forced refresh per sync (#143).** A grant
  revoked at Google while the cached access token is still unexpired
  answers 401 (:class:`GmailUnauthorized`). The first one in a sync asks
  the connector to refresh and retries that call once: a dead grant then
  raises :class:`GmailReauthRequired` (→ ``reauth_required``, so the card
  offers Reconnect), a transient 401 recovers, and any further 401 in the
  same sync is an ordinary error. No loop is possible: the allowance is a
  boolean reset only at the start of ``run_sync``.
* **Not connected is a no-op, not an error (#141).** With no linked
  account (no token file) a sync returns ``error="not_connected"`` before
  the first state write and before any connector call. The poll loop
  starts with the app, so without this gate a never-connected install
  recorded a failure and, after "Disconnect & delete", a restart re-created
  the ``gmail_sync_state`` row ADR-009 promises is gone. The gate is an
  injected ``account_linked`` callable so this module still depends on the
  connector seam only, not on the OAuth service.
* Clock, sleep, "now" and jitter are injectable so the tests assert on
  recorded delays instead of waiting.

The processor seam (:data:`MessageProcessor`) is where #75 (pre-filter)
and #76 (extractor) plug in; the shipped default only counts.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.connectors.gmail import (
    GmailConnector,
    GmailHistoryExpired,
    GmailMessage,
    GmailRateLimited,
    GmailUnauthorized,
)
from app.core.config import settings
from app.models.gmail_sync_state import SINGLETON_ID, GmailSyncStateRecord
from app.services.gmail_auth import GmailReauthRequired

logger = logging.getLogger(__name__)

#: Value of ``last_error`` while the loop is paused waiting for a reconnect.
REAUTH_REQUIRED = "reauth_required"
#: ``SyncResult.error`` when no account is linked; never written to the DB.
NOT_CONNECTED = "not_connected"

#: Google's documented backoff cap ("typically 32 or 64 seconds").
MAX_BACKOFF_SECONDS = 64.0
#: Rate-limit retries before the sync gives up for this poll.
MAX_RATE_LIMIT_RETRIES = 5

#: Where #75/#76 plug in: receives each new message, may raise to veto the
#: cursor advance. Must not persist ``body_text`` (ADR-009).
MessageProcessor = Callable[[GmailMessage], Awaitable[None]]

SyncKind = Literal["full", "partial"]


class GmailSyncBusy(RuntimeError):
    """``run_sync`` was called while another sync is in progress."""


class CountingProcessor:
    """Default no-op processor: counts messages so status can report work done."""

    def __init__(self) -> None:
        self.processed = 0

    async def __call__(self, message: GmailMessage) -> None:
        """Drop the message (body included) after counting it."""
        self.processed += 1


@dataclass(frozen=True)
class SyncState:
    """Mirror of the single ``gmail_sync_state`` row (#71)."""

    history_id: str | None = None
    last_full_sync_at: datetime | None = None
    last_partial_sync_at: datetime | None = None
    status: str = "idle"  # idle | syncing | error
    last_error: str | None = None


@dataclass(frozen=True)
class SyncResult:
    """Outcome of one ``run_sync``; ``error`` is ``None`` on success."""

    kind: SyncKind
    fetched: int
    history_id: str | None
    error: str | None = None


class SyncStateStore(Protocol):
    """Persistence seam for :class:`SyncState` (Postgres in-app, memory in tests)."""

    async def load(self) -> SyncState:
        """Return the current state (defaults when no row exists)."""
        ...

    async def save(self, state: SyncState) -> None:
        """Upsert the single state row."""
        ...


class PostgresSyncStateStore:
    """``gmail_sync_state`` singleton row via ``INSERT … ON CONFLICT DO UPDATE``."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def load(self) -> SyncState:
        """Read the row (``id = 1``); defaults if the first sync hasn't run."""
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(GmailSyncStateRecord).where(
                        GmailSyncStateRecord.id == SINGLETON_ID
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            return SyncState()
        return SyncState(
            history_id=row.history_id,
            last_full_sync_at=row.last_full_sync_at,
            last_partial_sync_at=row.last_partial_sync_at,
            status=row.status,
            last_error=row.last_error,
        )

    async def save(self, state: SyncState) -> None:
        """Upsert every column of the singleton row in one statement."""
        values: dict[str, Any] = {
            "id": SINGLETON_ID,
            "history_id": state.history_id,
            "last_full_sync_at": state.last_full_sync_at,
            "last_partial_sync_at": state.last_partial_sync_at,
            "status": state.status,
            "last_error": state.last_error,
        }
        statement = insert(GmailSyncStateRecord).values(**values)
        statement = statement.on_conflict_do_update(
            index_elements=[GmailSyncStateRecord.id],
            set_={key: value for key, value in values.items() if key != "id"},
        )
        async with self._sessions() as session, session.begin():
            await session.execute(statement)


class _GetThrottle:
    """Sliding-window limiter: at most ``max_per_minute`` acquisitions per 60 s."""

    def __init__(
        self,
        max_per_minute: int,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._max = max_per_minute
        self._clock = clock
        self._sleep = sleep
        self._stamps: deque[float] = deque()

    async def acquire(self) -> None:
        """Wait until another ``messages.get`` fits in the current minute."""
        self._prune()
        if len(self._stamps) >= self._max:
            # Wait until the oldest call in the window ages out of it.
            await self._sleep(60.0 - (self._clock() - self._stamps[0]))
            self._prune()
        self._stamps.append(self._clock())

    def _prune(self) -> None:
        now = self._clock()
        while self._stamps and now - self._stamps[0] >= 60.0:
            self._stamps.popleft()


class GmailSyncService:
    """Full/partial Gmail sync with throttling, backoff and a poll loop.

    Constructor arguments (documented here so ``__init__`` stays inside the
    40-line ratchet):

    Args:
        connector: Mailbox source (REST today; MCP-backed later).
        state_store: Where the cursor/status row lives.
        processor: Receives every new message; ``None`` → counting no-op.
        lookback_days / max_gets_per_minute / poll_interval_seconds:
            Override the ``GMAIL_*`` settings (tests).
        account_linked: Returns whether an account is linked at all (a
            token file exists, usable or not). ``False`` makes a sync a
            no-op (#141). ``None`` → always assume linked (tests).
        clock / sleep / now / jitter: Injectable time sources for tests.
    """

    def __init__(
        self,
        connector: GmailConnector,
        state_store: SyncStateStore,
        processor: MessageProcessor | None = None,
        *,
        lookback_days: int | None = None,
        max_gets_per_minute: int | None = None,
        poll_interval_seconds: float | None = None,
        account_linked: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        jitter: Callable[[], float] = random.random,
    ) -> None:
        """Wire the sync to its seams; see the class docstring for each argument."""
        self._connector = connector
        self._store = state_store
        self._processor: MessageProcessor = processor or CountingProcessor()
        self._lookback_days = lookback_days or settings.gmail_initial_lookback_days
        self._poll_interval = (
            poll_interval_seconds
            if poll_interval_seconds is not None
            else settings.gmail_poll_interval_minutes * 60.0
        )
        self._account_linked = account_linked
        self._sleep = sleep
        self._now = now
        self._jitter = jitter
        self._throttle = _GetThrottle(
            max_gets_per_minute or settings.gmail_max_gets_per_minute, clock, sleep
        )
        self._lock = asyncio.Lock()
        # True once this sync has used its single forced refresh (#143).
        self._refresh_spent = False

    @property
    def is_syncing(self) -> bool:
        """True while a ``run_sync`` holds the lock."""
        return self._lock.locked()

    # --- public entry points ---------------------------------------------

    async def state(self) -> SyncState:
        """Current cursor/status row, for ``/gmail/status``."""
        return await self._store.load()

    async def run_sync(self) -> SyncResult:
        """Run one sync (partial if a cursor exists, else full) and record it.

        Never raises for sync failures: they land in the state row as
        ``status="error"`` / ``last_error`` and in the returned result.
        With no linked account the sync is skipped entirely: nothing is
        written and nothing is fetched (#141).

        Raises:
            GmailSyncBusy: another sync is already running.
        """
        if self._lock.locked():
            raise GmailSyncBusy("a Gmail sync is already running")
        if self._account_linked is not None and not self._account_linked():
            # Checked before the first save: "not connected" is not a sync
            # failure, and the state row must not exist before a connect.
            logger.debug("Gmail sync skipped: no account connected")
            return SyncResult("partial", 0, None, NOT_CONNECTED)
        async with self._lock:
            self._refresh_spent = False  # one forced refresh per sync (#143)
            state = await self._store.load()
            await self._store.save(replace(state, status="syncing"))
            try:
                result, state = await self._sync_from(state)
            except GmailReauthRequired:
                logger.info("Gmail sync paused: reconnect required")
                await self._store.save(
                    replace(state, status="error", last_error=REAUTH_REQUIRED)
                )
                return SyncResult("partial", 0, state.history_id, REAUTH_REQUIRED)
            except Exception as exc:
                error = _describe_error(exc)
                logger.error("Gmail sync failed: %s", error)
                await self._store.save(replace(state, status="error", last_error=error))
                return SyncResult("partial", 0, state.history_id, error)
            await self._store.save(replace(state, status="idle", last_error=None))
            return result

    async def run_forever(self) -> None:
        """Poll loop for :class:`~app.core.jobs.SingletonTask`: sync, sleep, repeat.

        A busy or failed tick is logged and the loop waits for the next
        interval; only cancellation stops it.
        """
        while True:
            try:
                await self.run_sync()
            except GmailSyncBusy:
                logger.debug("Gmail poll skipped: manual sync in progress")
            except Exception:  # run_sync swallows sync errors; this is a bug guard
                logger.exception("Gmail poll loop tick failed")
            await self._sleep(self._poll_interval)

    # --- sync strategies -------------------------------------------------

    async def _sync_from(self, state: SyncState) -> tuple[SyncResult, SyncState]:
        """Choose partial vs full; expired cursor → full."""
        if state.history_id is None:
            return await self._full_sync(state)
        try:
            return await self._partial_sync(state)
        except GmailHistoryExpired:
            logger.info("Gmail historyId expired; running bounded full sync")
            return await self._full_sync(state)

    async def _full_sync(self, state: SyncState) -> tuple[SyncResult, SyncState]:
        """List the lookback window, fetch + process everything, store the cursor."""
        query = f"newer_than:{self._lookback_days}d"
        ids = await self._with_backoff(lambda: self._connector.list_message_ids(query))
        newest_history_id: str | None = None
        fetched = 0
        for message_id in ids:
            message = await self._fetch(message_id)
            if message is None:
                continue
            await self._process(message)
            fetched += 1
            if newest_history_id is None:
                # messages.list is newest-first: the first one fetched is the
                # cursor to continue from (Google's sync guide).
                newest_history_id = message.history_id
        history_id = newest_history_id if newest_history_id else state.history_id
        new_state = replace(state, history_id=history_id, last_full_sync_at=self._now())
        return SyncResult("full", fetched, history_id), new_state

    async def _partial_sync(self, state: SyncState) -> tuple[SyncResult, SyncState]:
        """Walk history from the cursor, process added mail, store the new cursor."""
        assert state.history_id is not None
        start = state.history_id
        page = await self._with_backoff(
            lambda: self._connector.list_added_message_ids(start)
        )
        fetched = 0
        for message_id in page.message_ids:
            message = await self._fetch(message_id)
            if message is None:
                continue
            await self._process(message)
            fetched += 1
        new_state = replace(
            state, history_id=page.history_id, last_partial_sync_at=self._now()
        )
        return SyncResult("partial", fetched, page.history_id), new_state

    # --- fetch / process helpers -----------------------------------------

    async def _process(self, message: GmailMessage) -> None:
        """Hand one message to the processor; a failure vetoes the cursor advance."""
        try:
            await self._processor(message)
        except Exception as exc:
            # Only the type and the id: the exception text may quote the body.
            raise _ProcessorFailed(
                f"{type(exc).__name__} while processing message {message.id}"
            ) from exc

    async def _fetch(self, message_id: str) -> GmailMessage | None:
        """Throttled, backed-off ``messages.get``; ``None`` if the mail is gone."""
        await self._throttle.acquire()
        try:
            return await self._with_backoff(
                lambda: self._connector.get_message(message_id)
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info(
                    "Gmail message %s vanished before fetch; skipped", message_id
                )
                return None
            raise

    async def _with_backoff(self, call: Callable[[], Awaitable[Any]]) -> Any:
        """Run one connector call under the retry policy.

        :class:`GmailRateLimited` → exponential backoff, up to
        ``MAX_RATE_LIMIT_RETRIES``. :class:`GmailUnauthorized` → one forced
        credential refresh and one retry, at most once per sync (#143); a
        second 401 propagates. A refresh that raises
        :class:`GmailReauthRequired` propagates to ``run_sync``.
        """
        attempt = 0
        while True:
            try:
                return await call()
            except GmailUnauthorized:
                if self._refresh_spent:
                    raise
                self._refresh_spent = True
                logger.info("Gmail answered 401; forcing one token refresh")
                await self._connector.refresh_credentials()
            except GmailRateLimited:
                attempt += 1
                if attempt > MAX_RATE_LIMIT_RETRIES:
                    raise
                delay = min(2.0**attempt + self._jitter(), MAX_BACKOFF_SECONDS)
                logger.warning("Gmail rate limited; retry %d in %.1fs", attempt, delay)
                await self._sleep(delay)


def _describe_error(exc: Exception) -> str:
    """Build ``last_error`` without copying message text into the DB.

    Connector/HTTP failures carry no email content, so their text is kept
    (truncated). Anything else is assumed to come from the processor,
    which has the body in hand, so only the exception type is recorded.
    """
    if isinstance(exc, _ProcessorFailed):
        return str(exc)
    connector_errors = (
        httpx.HTTPError,
        GmailRateLimited,
        GmailHistoryExpired,
        GmailUnauthorized,
    )
    if isinstance(exc, connector_errors):
        return f"{type(exc).__name__}: {exc}"[:300]
    return f"{type(exc).__name__} during Gmail sync"


class _ProcessorFailed(RuntimeError):
    """Wraps a processor exception with the message id for ``last_error``."""


__all__ = [
    "NOT_CONNECTED",
    "REAUTH_REQUIRED",
    "CountingProcessor",
    "GmailSyncBusy",
    "GmailSyncService",
    "MessageProcessor",
    "PostgresSyncStateStore",
    "SyncResult",
    "SyncState",
    "SyncStateStore",
]
