"""Tests for the reminder scheduler loop (#78).

Three layers, mirroring the module:

* **``fire_due_reminders``** (needs Postgres via ``require_db``) — the single
  transition function: ``scheduled → due`` once ``remind_at`` has passed,
  ``snoozed → due`` once ``snooze_until`` has passed, and nothing else
  moves. Rows are real so the CHECK constraint and the ``(state,
  remind_at)`` index are exercised, not mocked.
* **``ReminderScheduler.run_forever``** — pure asyncio with an injected
  clock and sleep: the first tick runs immediately (startup catch-up),
  later ticks wait the configured interval, a failing tick is logged and
  the loop continues, and cancellation is clean.
* **Lifespan wiring** — the loop starts only when ``GMAIL_ENABLED`` is on
  (reminders only exist via Gmail in M5) and is cancelled on shutdown.

Time is never slept for real: every wait goes through the injected
``sleep`` so the whole file runs in well under a second.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.email_fact import EmailFactRecord
from app.models.reminder import ReminderRecord
from app.services.reminder_scheduler import (
    ReminderScheduler,
    fire_due_reminders,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
PREFIX = "msg-sched-"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_scheduler_interval_default_is_60s() -> None:
    assert Settings(_env_file=None).reminder_scheduler_interval_seconds == 60


def test_scheduler_interval_binds_from_env_name(monkeypatch) -> None:
    monkeypatch.setenv("REMINDER_SCHEDULER_INTERVAL_SECONDS", "5")
    assert Settings(_env_file=None).reminder_scheduler_interval_seconds == 5


def test_scheduler_interval_rejects_zero(monkeypatch) -> None:
    monkeypatch.setenv("REMINDER_SCHEDULER_INTERVAL_SECONDS", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


# ---------------------------------------------------------------------------
# fire_due_reminders — real rows
# ---------------------------------------------------------------------------


def make_fact(message_id: str) -> EmailFactRecord:
    """A stored bill fact for reminders to hang off (FK is NOT NULL)."""
    return EmailFactRecord(
        source_message_id=PREFIX + message_id,
        source_thread_id="thr-sched",
        sender="billing@example.com.au",
        subject="Your bill",
        received_at=NOW - timedelta(days=1),
        kind="bill",
        payee="Southbank Energy",
        amount=Decimal("184.20"),
        currency="AUD",
        due_date=date(2026, 12, 18),
        is_autopay=False,
        is_paid_receipt=False,
        evidence="Total amount due: $184.20",
        confidence="high",
        model_confidence=0.9,
        extractor_version="test/bill-00000000",
    )


def make_reminder(fact_id: UUID, state: str, **overrides: Any) -> ReminderRecord:
    """A reminder in ``state``; ``remind_at`` defaults to one hour before NOW."""
    fields: dict[str, Any] = {
        "fact_id": fact_id,
        "dedupe_key": f"sched:{uuid4()}",
        "title": "Southbank Energy — AUD 184.20 due 18 Dec",
        "due_date": date(2026, 12, 18),
        "remind_at": NOW - timedelta(hours=1),
        "state": state,
    }
    fields.update(overrides)
    return ReminderRecord(**fields)


@pytest.fixture
async def sched_session(require_db) -> AsyncIterator[AsyncSession]:
    """Session on the test DB; wipes this module's facts (cascade → reminders)."""
    from app.core.database import AsyncSessionLocal

    async def _clean() -> None:
        async with AsyncSessionLocal() as s, s.begin():
            await s.execute(
                delete(EmailFactRecord).where(
                    EmailFactRecord.source_message_id.like(PREFIX + "%")
                )
            )

    await _clean()
    async with AsyncSessionLocal() as session:
        yield session
    await _clean()


async def seed(session: AsyncSession, *reminders_by_state: tuple[str, dict]) -> dict:
    """Store one fact and one reminder per ``(state, overrides)``; return id→state."""
    fact = make_fact(str(uuid4()))
    session.add(fact)
    await session.flush()
    rows = [make_reminder(fact.id, state, **ov) for state, ov in reminders_by_state]
    session.add_all(rows)
    await session.commit()
    return {r.id: r.state for r in rows}


async def states(session: AsyncSession, ids: list[UUID]) -> dict[UUID, str]:
    session.expire_all()
    result = await session.execute(
        select(ReminderRecord.id, ReminderRecord.state).where(
            ReminderRecord.id.in_(ids)
        )
    )
    return {row.id: row.state for row in result}


async def test_fire_flips_scheduled_to_due_when_remind_at_passed(sched_session):
    ids = await seed(sched_session, ("scheduled", {}))

    fired = await fire_due_reminders(sched_session, NOW)
    await sched_session.commit()

    assert fired == 1
    assert list((await states(sched_session, list(ids))).values()) == ["due"]


async def test_fire_leaves_future_scheduled_alone(sched_session):
    ids = await seed(
        sched_session,
        ("scheduled", {"remind_at": NOW + timedelta(minutes=1)}),
    )

    assert await fire_due_reminders(sched_session, NOW) == 0
    await sched_session.commit()
    assert list((await states(sched_session, list(ids))).values()) == ["scheduled"]


async def test_fire_flips_snoozed_to_due_when_snooze_until_passed(sched_session):
    ids = await seed(
        sched_session,
        ("snoozed", {"snooze_until": NOW - timedelta(seconds=1)}),
        ("snoozed", {"snooze_until": NOW + timedelta(hours=2)}),
    )

    fired = await fire_due_reminders(sched_session, NOW)
    await sched_session.commit()

    assert fired == 1
    assert sorted((await states(sched_session, list(ids))).values()) == [
        "due",
        "snoozed",
    ]


async def test_fire_ignores_snoozed_rows_without_snooze_until(sched_session):
    # A snoozed row with no snooze_until is a user-owned state the scheduler
    # must never guess about, even though remind_at is in the past.
    ids = await seed(sched_session, ("snoozed", {"snooze_until": None}))

    assert await fire_due_reminders(sched_session, NOW) == 0
    await sched_session.commit()
    assert list((await states(sched_session, list(ids))).values()) == ["snoozed"]


async def test_fire_never_touches_other_states(sched_session):
    ids = await seed(
        sched_session,
        ("needs_review", {}),
        ("done", {}),
        ("dismissed", {}),
        ("due", {}),
    )

    assert await fire_due_reminders(sched_session, NOW) == 0
    await sched_session.commit()
    assert (await states(sched_session, list(ids))) == ids


async def test_fire_counts_both_transitions_in_one_tick(sched_session):
    ids = await seed(
        sched_session,
        ("scheduled", {}),
        ("scheduled", {"remind_at": NOW - timedelta(days=3)}),  # catch-up
        ("snoozed", {"snooze_until": NOW}),  # boundary: <= fires
        ("scheduled", {"remind_at": NOW + timedelta(seconds=1)}),
    )

    fired = await fire_due_reminders(sched_session, NOW)
    await sched_session.commit()

    assert fired == 3
    assert sorted((await states(sched_session, list(ids))).values()) == [
        "due",
        "due",
        "due",
        "scheduled",
    ]


async def test_fire_rejects_naive_now(sched_session):
    with pytest.raises(ValueError, match="timezone-aware"):
        await fire_due_reminders(sched_session, NOW.replace(tzinfo=None))


async def test_scheduler_tick_commits_via_session_factory(sched_session):
    """``tick`` opens its own session and commits — the loop has no caller."""
    from app.core.database import AsyncSessionLocal

    ids = await seed(sched_session, ("scheduled", {}))
    scheduler = ReminderScheduler(
        AsyncSessionLocal, clock=lambda: NOW, sleep=_never_sleep
    )

    assert await scheduler.tick() == 1
    assert list((await states(sched_session, list(ids))).values()) == ["due"]


# ---------------------------------------------------------------------------
# run_forever — injected clock/sleep, no Postgres
# ---------------------------------------------------------------------------


async def _never_sleep(_: float) -> None:  # pragma: no cover - placeholder
    raise AssertionError("tick() must not sleep")


class FakeSleeper:
    """Records requested delays; blocks until ``release`` so tests drive ticks."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self._gate = asyncio.Event()

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        await self._gate.wait()
        self._gate.clear()

    def release(self) -> None:
        self._gate.set()


def make_scheduler(
    fire: Callable[..., Any], sleeper: FakeSleeper, interval: int = 60
) -> ReminderScheduler:
    """Scheduler whose transition function is ``fire`` (a stand-in for the DB)."""
    return ReminderScheduler(
        session_factory=_FakeSessionFactory,
        interval_seconds=interval,
        clock=lambda: NOW,
        sleep=sleeper,
        fire=fire,
    )


class _FakeSessionFactory:
    """Async context manager standing in for ``AsyncSessionLocal``."""

    async def __aenter__(self) -> "_FakeSessionFactory":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def commit(self) -> None:
        return None


async def _settle() -> None:
    """Let every ready task run (two hops: tick body, then the sleep call)."""
    for _ in range(5):
        await asyncio.sleep(0)


async def test_run_forever_ticks_immediately_then_waits_interval() -> None:
    calls: list[datetime] = []

    async def fire(session: Any, now: datetime) -> int:
        calls.append(now)
        return 0

    sleeper = FakeSleeper()
    task = asyncio.create_task(make_scheduler(fire, sleeper, interval=7).run_forever())
    await _settle()

    # Catch-up: the first tick ran before any sleep.
    assert calls == [NOW]
    assert sleeper.delays == [7]

    sleeper.release()
    await _settle()
    assert calls == [NOW, NOW]
    assert sleeper.delays == [7, 7]

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_run_forever_survives_failing_tick(caplog) -> None:
    attempts = 0

    async def fire(session: Any, now: datetime) -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("db hiccup")
        return 2

    sleeper = FakeSleeper()
    task = asyncio.create_task(make_scheduler(fire, sleeper).run_forever())
    with caplog.at_level("ERROR", logger="app.services.reminder_scheduler"):
        await _settle()
        sleeper.release()
        await _settle()

    assert attempts == 2
    assert "db hiccup" in caplog.text
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_run_forever_cancels_cleanly_mid_sleep() -> None:
    async def fire(session: Any, now: datetime) -> int:
        return 0

    sleeper = FakeSleeper()
    task = asyncio.create_task(make_scheduler(fire, sleeper).run_forever())
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()


def test_scheduler_interval_defaults_from_settings(monkeypatch) -> None:
    import app.services.reminder_scheduler as mod

    monkeypatch.setattr(mod.settings, "reminder_scheduler_interval_seconds", 11)
    scheduler = ReminderScheduler(_FakeSessionFactory)
    assert scheduler.interval_seconds == 11


# ---------------------------------------------------------------------------
# Lifespan wiring
# ---------------------------------------------------------------------------


async def test_lifespan_starts_scheduler_only_when_gmail_enabled(monkeypatch):
    import app.api.gmail as gmail_api
    import app.main as main_module
    import app.services.reminder_scheduler as sched_mod

    async def fake_init_db() -> None:
        return None

    monkeypatch.setattr(main_module, "init_db", fake_init_db)

    class FakeGmailService:
        async def run_forever(self) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(gmail_api, "_get_sync_service", lambda: FakeGmailService())

    events: list[str] = []

    class FakeScheduler:
        async def run_forever(self) -> None:
            events.append("started")
            try:
                await asyncio.Event().wait()
            finally:
                events.append("cancelled")

    monkeypatch.setattr(sched_mod, "_build_scheduler", lambda: FakeScheduler())

    async with main_module.lifespan(main_module.app):
        await asyncio.sleep(0)
        assert sched_mod._scheduler_task.is_running() is False
    assert events == []

    monkeypatch.setattr(main_module.settings, "gmail_enabled", True)
    async with main_module.lifespan(main_module.app):
        await asyncio.sleep(0)
        assert sched_mod._scheduler_task.is_running() is True
    await asyncio.sleep(0)
    assert events == ["started", "cancelled"]
    assert sched_mod._scheduler_task.is_running() is False
