"""Tests for the reminder planner (#77, design doc §5).

Three layers, from pure to persistent:

* **Settings** — the three ``REMINDER_*`` knobs exist, default to the
  2026-12-03 decision (1 day, 09:00, Australia/Melbourne) and reject
  nonsense (unknown zone, bad time, negative lead).
* **Pure helpers** — ``dedupe_key`` normalisation and ``compute_remind_at``
  across both Melbourne DST transitions (first Sunday of April and October),
  asserting the exact stored UTC instant so a naive-datetime regression is
  caught, not just "some timezone was applied".
* **``ReminderPlanner.plan``** (needs Postgres via ``require_db``) — state
  machine, autopay label, paid receipts, the golden duplicate case
  (bill + reminder + final notice → one row), idempotent re-planning, and
  what happens when a re-extracted fact changes amount.

The clock is injected so every state decision is deterministic.
"""

import json
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.email_fact import EmailFactRecord
from app.models.reminder import ReminderRecord
from app.services.reminder_planner import (
    ReminderPlanner,
    compute_remind_at,
    dedupe_key,
)

MEL = ZoneInfo("Australia/Melbourne")
UTC = timezone.utc
FIXTURES = Path(__file__).parent / "eval" / "fixtures" / "emails"

# A fixed "now" well before the golden bill's 2026-12-18 due date.
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)  # 14:00 AEDT


def fixed_clock(at: datetime) -> Callable[[], datetime]:
    """Return a clock that always reports ``at`` (must be UTC-aware)."""
    return lambda: at


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_reminder_settings_defaults_match_decision_4() -> None:
    settings = Settings(_env_file=None)

    assert settings.reminder_lead_days == 1
    assert settings.reminder_time_of_day == time(9, 0)
    assert settings.reminder_timezone == "Australia/Melbourne"


def test_reminder_settings_bind_from_env_names(monkeypatch) -> None:
    monkeypatch.setenv("REMINDER_LEAD_DAYS", "3")
    monkeypatch.setenv("REMINDER_TIME_OF_DAY", "18:30")
    monkeypatch.setenv("REMINDER_TIMEZONE", "Australia/Sydney")

    settings = Settings(_env_file=None)

    assert settings.reminder_lead_days == 3
    assert settings.reminder_time_of_day == time(18, 30)
    assert settings.reminder_timezone == "Australia/Sydney"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("REMINDER_TIMEZONE", "Mars/Olympus_Mons"),
        ("REMINDER_TIME_OF_DAY", "nine am"),
        ("REMINDER_LEAD_DAYS", "-1"),
    ],
)
def test_reminder_settings_reject_invalid(monkeypatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


# ---------------------------------------------------------------------------
# dedupe_key: sha256 of normalised payee | amount | currency | due_date
# ---------------------------------------------------------------------------


def test_dedupe_key_is_sha256_hex() -> None:
    key = dedupe_key("Southbank Energy", Decimal("184.20"), "AUD", date(2026, 12, 18))
    assert len(key) == 64
    assert all(c in "0123456789abcdef" for c in key)


def test_dedupe_key_ignores_case_whitespace_and_amount_formatting() -> None:
    base = dedupe_key("Southbank Energy", Decimal("184.20"), "AUD", date(2026, 12, 18))
    assert (
        dedupe_key("  southbank   ENERGY ", Decimal("184.2"), "aud", date(2026, 12, 18))
        == base
    )
    assert (
        dedupe_key("Southbank Energy", Decimal("184.200"), "AUD", date(2026, 12, 18))
        == base
    )


@pytest.mark.parametrize(
    "variant",
    [
        ("Southbank Energy", Decimal("184.21"), "AUD", date(2026, 12, 18)),
        ("Southbank Energy", Decimal("184.20"), "NZD", date(2026, 12, 18)),
        ("Southbank Energy", Decimal("184.20"), "AUD", date(2026, 12, 19)),
        ("Southbank Water", Decimal("184.20"), "AUD", date(2026, 12, 18)),
    ],
)
def test_dedupe_key_changes_when_any_field_changes(variant: tuple[Any, ...]) -> None:
    base = dedupe_key("Southbank Energy", Decimal("184.20"), "AUD", date(2026, 12, 18))
    assert dedupe_key(*variant) != base


# ---------------------------------------------------------------------------
# compute_remind_at across Melbourne DST (AEDT = UTC+11, AEST = UTC+10)
# ---------------------------------------------------------------------------

# 2026: DST ends Sunday 5 April (03:00 AEDT → 02:00 AEST) and starts
# Sunday 4 October (02:00 AEST → 03:00 AEDT). With lead = 1 day, a bill
# due the day after each transition reminds *on* the transition day.
DST_CASES = [
    # (due_date, expected remind_at in UTC): 09:00 local the day before.
    (date(2026, 4, 5), datetime(2026, 4, 3, 22, 0, tzinfo=UTC)),  # 4 Apr, AEDT
    (date(2026, 4, 6), datetime(2026, 4, 4, 23, 0, tzinfo=UTC)),  # 5 Apr, AEST
    (date(2026, 10, 4), datetime(2026, 10, 2, 23, 0, tzinfo=UTC)),  # 3 Oct, AEST
    (date(2026, 10, 5), datetime(2026, 10, 3, 22, 0, tzinfo=UTC)),  # 4 Oct, AEDT
]


@pytest.mark.parametrize(("due", "expected"), DST_CASES)
def test_compute_remind_at_across_dst(due: date, expected: datetime) -> None:
    got = compute_remind_at(due, lead_days=1, time_of_day=time(9, 0), tz=MEL)

    assert got == expected
    assert got.tzinfo is not None and got.utcoffset() == timedelta(0)


def test_compute_remind_at_honours_lead_and_time() -> None:
    got = compute_remind_at(
        date(2026, 12, 18), lead_days=3, time_of_day=time(18, 30), tz=MEL
    )
    # 15 Dec 18:30 AEDT (+11) → 07:30 UTC
    assert got == datetime(2026, 12, 15, 7, 30, tzinfo=UTC)


# ---------------------------------------------------------------------------
# ReminderPlanner.plan — Postgres-backed
# ---------------------------------------------------------------------------

PREFIX = "msg-plan-"


def _load_expected(fixture_id: str) -> dict[str, Any]:
    data = json.loads((FIXTURES / f"{fixture_id}.json").read_text())
    return {**data["expected"], "received_at": data["received_at"]}


def make_fact(message_id: str, **overrides: Any) -> EmailFactRecord:
    """Build a high-confidence AUD bill fact; override any column."""
    fields: dict[str, Any] = {
        "source_message_id": PREFIX + message_id,
        "source_thread_id": "thr-plan",
        "sender": "billing@southbankenergy.example.com.au",
        "subject": "Your bill",
        "received_at": datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
        "kind": "bill",
        "payee": "Southbank Energy",
        "amount": Decimal("184.20"),
        "currency": "AUD",
        "due_date": date(2026, 12, 18),
        "is_autopay": False,
        "is_paid_receipt": False,
        "evidence": "Total amount due: $184.20",
        "confidence": "high",
        "model_confidence": 0.9,
        "extractor_version": "test/bill-00000000",
    }
    fields.update(overrides)
    return EmailFactRecord(**fields)


def fact_from_fixture(fixture_id: str) -> EmailFactRecord:
    """Turn a golden fixture's ``expected`` block into a stored fact."""
    exp = _load_expected(fixture_id)
    return make_fact(
        fixture_id,
        payee=exp["payee"],
        amount=Decimal(exp["amount"]),
        currency=exp["currency"],
        due_date=date.fromisoformat(exp["due_date"]),
        is_autopay=exp["is_autopay"],
        is_paid_receipt=exp["is_paid_receipt"],
        evidence=exp["evidence"],
        confidence=exp["confidence"],
        received_at=datetime.fromisoformat(exp["received_at"]),
    )


@pytest.fixture
async def plan_session(require_db) -> AsyncIterator[AsyncSession]:
    """A session on the test DB; removes this module's facts (and, via
    cascade, their reminders) before and after each test."""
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


async def store(session: AsyncSession, *facts: EmailFactRecord) -> list[UUID]:
    session.add_all(facts)
    await session.commit()
    return [f.id for f in facts]


async def reminders_for(session: AsyncSession, *fact_ids: UUID) -> list[ReminderRecord]:
    result = await session.execute(
        select(ReminderRecord)
        .where(ReminderRecord.fact_id.in_(fact_ids))
        .order_by(ReminderRecord.created_at)
    )
    return list(result.scalars())


def planner(now: datetime = NOW) -> ReminderPlanner:
    return ReminderPlanner(settings=Settings(_env_file=None), clock=fixed_clock(now))


async def test_plan_schedules_high_confidence_bill(plan_session) -> None:
    (fact_id,) = await store(plan_session, make_fact("bill"))

    reminder = await planner().plan(plan_session, fact_id)
    await plan_session.commit()

    assert reminder is not None
    assert reminder.state == "scheduled"
    assert reminder.overdue is False
    assert reminder.due_date == date(2026, 12, 18)
    # 17 Dec 09:00 AEDT → 16 Dec 22:00 UTC
    assert reminder.remind_at == datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
    assert reminder.dedupe_key == dedupe_key(
        "Southbank Energy", Decimal("184.20"), "AUD", date(2026, 12, 18)
    )
    assert "Southbank Energy" in reminder.title and "184.20" in reminder.title
    assert "autopay" not in reminder.title.lower()


async def test_plan_returns_none_for_unknown_fact(plan_session) -> None:
    assert await planner().plan(plan_session, UUID(int=0)) is None


async def test_plan_low_confidence_needs_review(plan_session) -> None:
    (fact_id,) = await store(plan_session, make_fact("low", confidence="low"))

    reminder = await planner().plan(plan_session, fact_id)

    assert reminder is not None and reminder.state == "needs_review"


async def test_plan_missing_due_date_needs_review(plan_session) -> None:
    (fact_id,) = await store(
        plan_session, make_fact("nodue", due_date=None, confidence="low")
    )

    reminder = await planner().plan(plan_session, fact_id)
    await plan_session.commit()

    assert reminder is not None and reminder.state == "needs_review"
    # Placeholder so the NOT NULL columns and the Upcoming sort still work:
    # the local date the email arrived, surfaced immediately.
    assert reminder.due_date == date(2026, 12, 2)
    assert reminder.remind_at == NOW
    assert "no due date" in reminder.title.lower()


async def test_plan_two_facts_without_due_date_do_not_collide(plan_session) -> None:
    a, b = await store(
        plan_session,
        make_fact("nodue-a", due_date=None, confidence="low"),
        make_fact("nodue-b", due_date=None, confidence="low"),
    )
    p = planner()

    ra = await p.plan(plan_session, a)
    rb = await p.plan(plan_session, b)
    await plan_session.commit()

    assert ra is not None and rb is not None and ra.id != rb.id


async def test_plan_paid_receipt_creates_nothing(plan_session) -> None:
    (fact_id,) = await store(plan_session, make_fact("paid", is_paid_receipt=True))

    assert await planner().plan(plan_session, fact_id) is None
    await plan_session.commit()
    assert await reminders_for(plan_session, fact_id) == []


async def test_plan_autopay_is_scheduled_and_labelled(plan_session) -> None:
    (fact_id,) = await store(plan_session, make_fact("autopay", is_autopay=True))

    reminder = await planner().plan(plan_session, fact_id)

    assert reminder is not None
    assert reminder.state == "scheduled"
    assert "autopay" in reminder.title.lower()


async def test_plan_remind_at_passed_but_due_today_or_later_is_due(
    plan_session,
) -> None:
    # Due 18 Dec; remind_at is 17 Dec 09:00 AEDT. "Now" is 18 Dec 08:00 AEDT.
    (fact_id,) = await store(plan_session, make_fact("due-today"))
    now = datetime(2026, 12, 18, 8, 0, tzinfo=MEL).astimezone(UTC)

    reminder = await planner(now).plan(plan_session, fact_id)

    assert reminder is not None
    assert reminder.state == "due"
    assert reminder.overdue is False


async def test_plan_due_date_passed_is_due_and_overdue(plan_session) -> None:
    (fact_id,) = await store(plan_session, make_fact("overdue"))
    now = datetime(2026, 12, 19, 0, 30, tzinfo=MEL).astimezone(UTC)

    reminder = await planner(now).plan(plan_session, fact_id)

    assert reminder is not None
    assert reminder.state == "due"
    assert reminder.overdue is True


async def test_overdue_uses_local_date_not_utc(plan_session) -> None:
    """23:30 UTC on 17 Dec is already 18 Dec in Melbourne: due, not overdue."""
    (fact_id,) = await store(plan_session, make_fact("tz-edge"))
    now = datetime(2026, 12, 17, 23, 30, tzinfo=UTC)

    reminder = await planner(now).plan(plan_session, fact_id)

    assert reminder is not None
    assert reminder.state == "due" and reminder.overdue is False


async def test_golden_duplicate_case_collapses_to_one_reminder(plan_session) -> None:
    """Bill + reminder email + final notice (same dedupe_group) → one row."""
    ids = await store(
        plan_session,
        fact_from_fixture("au-electricity-bill"),
        fact_from_fixture("au-electricity-reminder"),
        fact_from_fixture("au-electricity-final-notice"),
    )
    p = planner()

    results = [await p.plan(plan_session, fid) for fid in ids]
    await plan_session.commit()

    assert all(r is not None for r in results)
    assert len({r.id for r in results if r is not None}) == 1
    rows = await reminders_for(plan_session, *ids)
    assert len(rows) == 1
    # The reminder cites the first email that produced it.
    assert rows[0].fact_id == ids[0]


async def test_replanning_same_fact_is_idempotent(plan_session) -> None:
    (fact_id,) = await store(plan_session, make_fact("idem"))
    p = planner()

    first = await p.plan(plan_session, fact_id)
    await plan_session.commit()
    second = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert first is not None and second is not None
    assert first.id == second.id
    assert len(await reminders_for(plan_session, fact_id)) == 1


async def test_replanning_does_not_reset_user_state(plan_session) -> None:
    """A later duplicate email must not undo done/dismissed/snoozed."""
    (fact_id,) = await store(plan_session, make_fact("done"))
    p = planner()
    reminder = await p.plan(plan_session, fact_id)
    assert reminder is not None
    reminder.state = "done"
    await plan_session.commit()

    again = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert again is not None and again.id == reminder.id
    assert again.state == "done"


async def test_replanning_promotes_needs_review_when_fact_improves(
    plan_session,
) -> None:
    (fact_id,) = await store(plan_session, make_fact("improve", confidence="low"))
    p = planner()
    low = await p.plan(plan_session, fact_id)
    await plan_session.commit()
    assert low is not None and low.state == "needs_review"

    fact = await plan_session.get(EmailFactRecord, fact_id)
    assert fact is not None
    fact.confidence = "high"
    await plan_session.commit()

    high = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert high is not None and high.id == low.id
    assert high.state == "scheduled"


async def test_amount_change_replaces_stale_reminder(plan_session) -> None:
    """A re-extracted fact with a new amount gets a new key; the old
    reminder for that fact is deleted rather than left as a duplicate."""
    (fact_id,) = await store(plan_session, make_fact("amount"))
    p = planner()
    old = await p.plan(plan_session, fact_id)
    await plan_session.commit()
    assert old is not None

    fact = await plan_session.get(EmailFactRecord, fact_id)
    assert fact is not None
    fact.amount = Decimal("190.00")
    await plan_session.commit()

    new = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert new is not None and new.id != old.id
    rows = await reminders_for(plan_session, fact_id)
    assert [r.id for r in rows] == [new.id]
    assert "190.00" in new.title


# ---------------------------------------------------------------------------
# User ownership (#145): a confirmed or edited reminder is not the planner's
# ---------------------------------------------------------------------------

OWNERSHIP_STAMPS = ["user_confirmed_at", "user_edited_at"]


@pytest.mark.parametrize("stamp", OWNERSHIP_STAMPS)
async def test_replanning_never_demotes_a_user_owned_reminder(
    plan_session, stamp: str
) -> None:
    """The fact is still low-confidence, but the user has vouched for it."""
    (fact_id,) = await store(plan_session, make_fact("own-low", confidence="low"))
    p = planner()
    reminder = await p.plan(plan_session, fact_id)
    assert reminder is not None and reminder.state == "needs_review"
    reminder.state = "scheduled"  # what the API's confirm does
    setattr(reminder, stamp, NOW)
    await plan_session.commit()

    again = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert again is not None and again.id == reminder.id
    assert again.state == "scheduled"


@pytest.mark.parametrize("stamp", OWNERSHIP_STAMPS)
async def test_duplicate_fact_does_not_rewrite_a_user_owned_reminder(
    plan_session, stamp: str
) -> None:
    """A second email with the same four values hits the same dedupe key;
    on a user-owned row that conflict must change nothing at all."""
    first_id, dup_id = await store(
        plan_session,
        make_fact("own-first"),
        make_fact("own-dup", confidence="low", is_autopay=True),
    )
    p = planner()
    reminder = await p.plan(plan_session, first_id)
    assert reminder is not None
    setattr(reminder, stamp, NOW)
    await plan_session.commit()
    title, remind_at, updated_at = (
        reminder.title,
        reminder.remind_at,
        reminder.updated_at,
    )

    again = await p.plan(plan_session, dup_id)
    await plan_session.commit()

    assert again is not None and again.id == reminder.id
    assert again.state == "scheduled"  # not needs_review from the low dup
    assert again.title == title  # no "(autopay)" label from the dup
    assert again.remind_at == remind_at
    assert again.updated_at == updated_at
    assert len(await reminders_for(plan_session, first_id, dup_id)) == 1


async def test_changed_fact_never_replaces_a_user_owned_reminder(
    plan_session,
) -> None:
    """Defence in depth: even if a fact changed under a user-owned reminder
    (``save_fact`` prevents it), the planner neither deletes the reminder
    nor plants a second one beside it."""
    (fact_id,) = await store(plan_session, make_fact("own-changed"))
    p = planner()
    reminder = await p.plan(plan_session, fact_id)
    assert reminder is not None
    reminder.user_confirmed_at = NOW
    fact = await plan_session.get(EmailFactRecord, fact_id)
    assert fact is not None
    fact.amount = Decimal("190.00")
    await plan_session.commit()
    title = reminder.title

    again = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert again is not None and again.id == reminder.id
    assert again.title == title
    assert [r.id for r in await reminders_for(plan_session, fact_id)] == [reminder.id]


async def test_user_owned_reminder_survives_its_fact_becoming_a_receipt(
    plan_session,
) -> None:
    (fact_id,) = await store(plan_session, make_fact("own-receipt"))
    p = planner()
    reminder = await p.plan(plan_session, fact_id)
    assert reminder is not None
    reminder.user_edited_at = NOW
    fact = await plan_session.get(EmailFactRecord, fact_id)
    assert fact is not None
    fact.is_paid_receipt = True
    await plan_session.commit()

    again = await p.plan(plan_session, fact_id)
    await plan_session.commit()

    assert again is not None and again.id == reminder.id
    assert len(await reminders_for(plan_session, fact_id)) == 1


# ---------------------------------------------------------------------------
# Public timing/identity helpers shared with the Reminders API (#79)
# ---------------------------------------------------------------------------


def _bill(**overrides: Any) -> EmailFactRecord:
    """In-memory (unsaved) bill fact for the pure helpers below."""
    fields: dict[str, Any] = {
        "payee": "Southbank Energy",
        "amount": Decimal("184.20"),
        "currency": "AUD",
        "due_date": date(2026, 12, 18),
        "is_autopay": False,
    }
    fields.update(overrides)
    return EmailFactRecord(**fields)


def test_timing_for_future_bill_is_scheduled() -> None:
    planner = ReminderPlanner(clock=fixed_clock(NOW))

    timing = planner.timing_for(date(2026, 12, 18))

    assert timing.remind_at == datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
    assert timing.state == "scheduled"
    assert timing.overdue is False


def test_timing_for_passed_remind_time_is_due_not_overdue() -> None:
    planner = ReminderPlanner(clock=fixed_clock(NOW))

    timing = planner.timing_for(date(2026, 12, 4))

    assert (timing.state, timing.overdue) == ("due", False)


def test_timing_for_past_due_date_is_due_and_overdue() -> None:
    planner = ReminderPlanner(clock=fixed_clock(NOW))

    timing = planner.timing_for(date(2026, 12, 2))

    assert (timing.state, timing.overdue) == ("due", True)


def test_fact_dedupe_key_uses_content_when_complete() -> None:
    from app.services.reminder_planner import fact_dedupe_key

    assert fact_dedupe_key(_bill()) == dedupe_key(
        "Southbank Energy", Decimal("184.20"), "AUD", date(2026, 12, 18)
    )


def test_fact_dedupe_key_falls_back_to_fact_id() -> None:
    from app.services.reminder_planner import fact_dedupe_key

    fact = _bill(amount=None, id=UUID("00000000-0000-0000-0000-000000000079"))

    assert fact_dedupe_key(fact) == "fact:00000000-0000-0000-0000-000000000079"


def test_fact_title_formats_money_date_and_autopay() -> None:
    from app.services.reminder_planner import fact_title

    assert (
        fact_title(_bill(is_autopay=True))
        == "Southbank Energy: AUD 184.20 due 18 Dec 2026 (autopay)"
    )
