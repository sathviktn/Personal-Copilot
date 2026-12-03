"""Reminder scheduler: the loop that makes reminders *fire* (ADR-009, #78).

The planner (#77) decides *when* a reminder should surface and writes
``remind_at``; this module is the clock that notices the moment has come.
Every ``REMINDER_SCHEDULER_INTERVAL_SECONDS`` it runs one tick that flips

* ``scheduled → due`` where ``remind_at <= now``, and
* ``snoozed  → due`` where ``snooze_until <= now``.

Design notes:

* **One transition function.** :func:`fire_due_reminders` is the *only*
  place a reminder becomes ``due``. In M5 "firing" is a state change the
  UI polls for; M7 (#42) attaches OS notifications to this same function
  rather than adding a second code path. Keep it that way.
* **Set-based, index-backed.** Both flips are single ``UPDATE`` statements
  whose ``WHERE`` matches the ``(state, remind_at)`` index declared on
  :class:`~app.models.reminder.ReminderRecord`; the tick costs the same
  with ten reminders or ten thousand.
* **Startup catch-up.** The loop ticks once *immediately* when it starts,
  then sleeps. A laptop that was asleep through 09:00, or an app that was
  closed for a week, surfaces every overdue reminder within a second of
  coming back rather than one interval later.
* **Fail-soft loop.** A tick that raises (Postgres restarting, say) is
  logged with its traceback and the loop waits for the next interval;
  only cancellation stops it. This mirrors ``GmailSyncService.run_forever``.
* **Injectable time.** ``clock`` and ``sleep`` are constructor arguments so
  the tests drive ticks deterministically without real waiting.

The loop is owned by one :class:`~app.core.jobs.SingletonTask`; the app
lifespan calls :func:`start_scheduler_loop` / :func:`stop_scheduler_loop`
only when ``GMAIL_ENABLED`` is on, because in M5 reminders exist only via
the Gmail pipeline.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, Protocol

from sqlalchemy import Result, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.config import settings
from app.core.jobs import SingletonTask
from app.models.reminder import ReminderRecord

logger = logging.getLogger(__name__)

#: Signature M7 hooks into: ``(session, now) -> number of reminders fired``.
FireFn = Callable[[AsyncSession, datetime], Awaitable[int]]


class _SessionFactory(Protocol):
    """The slice of ``AsyncSessionLocal`` the scheduler needs (for test fakes)."""

    def __call__(self) -> Any: ...


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _rows_updated(result: Result[Any]) -> int:
    """Row count of an UPDATE; ``Result`` is typed generically so go via getattr."""
    return int(getattr(result, "rowcount", 0) or 0)


async def fire_due_reminders(session: AsyncSession, now: datetime) -> int:
    """Flip every reminder whose moment has come to ``due``; return the count.

    **This is the single transition hook for reminder firing.** In M5 the
    state change is the whole event (the Upcoming panel polls for ``due``
    rows); M7 (#42) sends OS notifications from here. Any future "a
    reminder just fired" behaviour belongs in or around this function,
    never in a second scheduler.

    Two set-based ``UPDATE``s, each served by the ``(state, remind_at)``
    index: ``scheduled → due`` where ``remind_at <= now`` and ``snoozed →
    due`` where ``snooze_until <= now``. A ``snoozed`` row with no
    ``snooze_until`` is user-owned and left alone; ``needs_review``,
    ``done``, ``dismissed`` and ``due`` are never touched. The caller owns
    the transaction (nothing is committed here).

    Args:
        session: Open async session; statements run in its transaction.
        now: Timezone-aware instant to compare against (injected, not the
            DB clock, so tests and catch-up are deterministic).

    Raises:
        ValueError: If ``now`` is naive — a naive comparison against a
            ``timestamptz`` column would silently assume the server zone.
    """
    if now.tzinfo is None:
        raise ValueError("fire_due_reminders: `now` must be timezone-aware (UTC)")
    scheduled = await _flip_to_due(session, now, "scheduled", ReminderRecord.remind_at)
    snoozed = await _flip_to_due(session, now, "snoozed", ReminderRecord.snooze_until)
    fired = scheduled + snoozed
    if fired:
        logger.info("Reminder scheduler fired %d reminder(s)", fired)
    return fired


async def _flip_to_due(
    session: AsyncSession, now: datetime, state: str, at: InstrumentedAttribute
) -> int:
    """One indexed ``UPDATE``: rows in ``state`` whose ``at <= now`` become ``due``.

    ``at IS NOT NULL`` is explicit (not just implied by ``<=``) so a
    ``snoozed`` row with no ``snooze_until`` is visibly excluded.
    """
    result = await session.execute(
        update(ReminderRecord)
        .where(ReminderRecord.state == state, at.is_not(None), at <= now)
        .values(state="due", updated_at=now)
    )
    return _rows_updated(result)


class ReminderScheduler:
    """Periodic driver for :func:`fire_due_reminders`.

    Each tick opens its own session from ``session_factory`` and commits,
    because the loop has no request to borrow a transaction from. ``fire``
    is injectable so the loop tests exercise timing without Postgres.
    """

    def __init__(
        self,
        session_factory: _SessionFactory,
        *,
        interval_seconds: int | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        fire: FireFn = fire_due_reminders,
    ) -> None:
        """Build a scheduler.

        Args:
            session_factory: ``AsyncSessionLocal`` (or a fake) — called once
                per tick as an async context manager.
            interval_seconds: Seconds between ticks; defaults to
                ``REMINDER_SCHEDULER_INTERVAL_SECONDS``.
            clock: Returns the aware "now" passed to ``fire``.
            sleep: Awaitable wait used between ticks (tests inject a fake).
            fire: The transition function; defaults to the real one.
        """
        self._session_factory = session_factory
        self.interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else settings.reminder_scheduler_interval_seconds
        )
        self._clock = clock
        self._sleep = sleep
        self._fire = fire

    async def tick(self) -> int:
        """Run one firing pass in its own committed transaction."""
        async with self._session_factory() as session:
            fired = await self._fire(session, self._clock())
            await session.commit()
            return fired

    async def run_forever(self) -> None:
        """Loop for :class:`SingletonTask`: tick, sleep, repeat.

        The first tick runs before the first sleep (startup catch-up). A
        failing tick is logged and the loop carries on; cancellation
        propagates so shutdown is clean.
        """
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Reminder scheduler tick failed; retrying next tick")
            await self._sleep(self.interval_seconds)


# --- lifespan wiring --------------------------------------------------------

_scheduler_task = SingletonTask()  # the periodic loop (lifespan-owned)


def _build_scheduler() -> ReminderScheduler:
    """Construct the production scheduler (patched in the lifespan test)."""
    from app.core.database import AsyncSessionLocal  # lazy: avoids engine at import

    return ReminderScheduler(AsyncSessionLocal)


def start_scheduler_loop() -> None:
    """Start the loop (called by the app lifespan when Gmail is enabled)."""
    _scheduler_task.ensure(_build_scheduler().run_forever)


def stop_scheduler_loop() -> None:
    """Cancel the loop on shutdown; safe to call when it never started."""
    _scheduler_task.cancel()
