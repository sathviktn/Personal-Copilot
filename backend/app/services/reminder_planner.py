"""Turn one stored bill fact into exactly one reminder (#77, design doc §5).

The planner sits between ``email_facts`` (written by the extractor, #76)
and ``reminders`` (read by the scheduler, #78, and the Upcoming panel). It
makes no LLM call; every decision here is deterministic and testable.

Load-bearing decisions:

* **Dedupe across emails.** ``dedupe_key`` is sha256 of the normalised
  ``payee | amount | currency | due_date``. A bill, its "reminder" email
  and its "final notice" carry the same four values, so they upsert onto
  one row (``ON CONFLICT (dedupe_key)``). The row keeps the ``fact_id`` of
  the first email that created it, so the citation is the original bill.
  Facts that lack any of the four fields can't be compared, so they get a
  per-fact key (``fact:<uuid>``) and never collide with each other.
* **Timezone.** ``remind_at`` is ``(due_date − REMINDER_LEAD_DAYS)`` at
  ``REMINDER_TIME_OF_DAY`` wall-clock time in ``REMINDER_TIMEZONE``, built
  with stdlib ``zoneinfo`` and stored as UTC. "Today" for overdue checks is
  also the *local* date, so 23:30 UTC is already tomorrow in Melbourne.
* **Who owns the state.** The planner owns ``needs_review``, ``scheduled``
  and ``due``. The user owns ``done``, ``dismissed`` and ``snoozed``; a
  later duplicate email refreshes the row's fields but never resets those.
* **A fact whose amount (or date, payee, currency) changes** on
  re-extraction gets a new key. The planner deletes reminders that this
  same fact created under its old key, then upserts under the new one, so a
  corrected bill replaces its stale reminder instead of sitting beside it.
  Rows created by *other* facts are left alone.

The caller owns the transaction: ``plan`` flushes but never commits, so the
pipeline processor (#132) can save the fact and plan its reminder atomically.
"""

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import case, delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.config import settings as app_settings
from app.models.email_fact import EmailFactRecord
from app.models.reminder import ReminderRecord

logger = logging.getLogger(__name__)

#: States the user sets; re-planning must never overwrite them.
USER_OWNED_STATES: tuple[str, ...] = ("done", "dismissed", "snoozed")

Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    """Default clock: timezone-aware UTC now."""
    return datetime.now(timezone.utc)


def dedupe_key(payee: str, amount: Decimal, currency: str, due_date: date) -> str:
    """Return sha256 hex of the normalised ``payee|amount|currency|due_date``.

    Normalisation makes cosmetic differences between emails irrelevant:
    payee is whitespace-collapsed and case-folded, amount is fixed to two
    decimal places (``184.2`` == ``184.20``), currency is upper-cased.
    """
    parts = (
        " ".join(payee.split()).casefold(),
        str(amount.quantize(Decimal("0.01"))),
        currency.strip().upper(),
        due_date.isoformat(),
    )
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def compute_remind_at(
    due_date: date, lead_days: int, time_of_day: time, tz: ZoneInfo
) -> datetime:
    """Return the UTC instant for ``time_of_day`` local, ``lead_days`` before due.

    ``datetime.combine(..., tzinfo=tz)`` attaches the zone's offset *for that
    date*, so 09:00 is 09:00 on both sides of a DST change. A wall-clock time
    that doesn't exist or occurs twice (inside the 02:00–03:00 DST hour)
    resolves with ``fold=0``, i.e. the earlier offset.
    """
    local = datetime.combine(due_date - timedelta(days=lead_days), time_of_day, tz)
    return local.astimezone(timezone.utc)


@dataclass(frozen=True)
class _Plan:
    """The column values the planner decided for one fact."""

    key: str
    title: str
    due_date: date
    remind_at: datetime
    state: str
    overdue: bool


class ReminderPlanner:
    """Plan reminders from facts using one global timing setting.

    Args:
        settings: Source of ``reminder_*`` values; defaults to app settings.
        clock: Returns timezone-aware "now"; injected so tests are exact.
    """

    def __init__(
        self, settings: Settings | None = None, clock: Clock = _utcnow
    ) -> None:
        cfg = settings or app_settings
        self.lead_days = cfg.reminder_lead_days
        self.time_of_day = cfg.reminder_time_of_day
        self.tz = ZoneInfo(cfg.reminder_timezone)
        self.clock = clock

    async def plan(self, session: AsyncSession, fact_id: UUID) -> ReminderRecord | None:
        """Create or refresh the one reminder for ``fact_id``.

        Returns:
            The reminder row, or ``None`` when the fact doesn't exist or is a
            paid receipt (receipts never produce a reminder; any reminder this
            fact made before re-extraction flipped it to a receipt is removed).
        """
        fact = await session.get(EmailFactRecord, fact_id)
        if fact is None:
            return None
        if fact.is_paid_receipt:
            await self._drop_stale(session, fact.id, keep_key=None)
            return None
        decision = self._decide(fact)
        await self._drop_stale(session, fact.id, keep_key=decision.key)
        reminder_id = await self._upsert(session, fact.id, decision)
        logger.info(
            "planned reminder %s for fact %s: %s", reminder_id, fact.id, decision.state
        )
        return await session.get(ReminderRecord, reminder_id, populate_existing=True)

    def _decide(self, fact: EmailFactRecord) -> _Plan:
        """Pick key, dates and state for a (non-receipt) fact."""
        now = self.clock()
        today = now.astimezone(self.tz).date()
        if fact.due_date is None:
            # Placeholder values keep NOT NULL columns and the Upcoming sort
            # meaningful: the local day the email arrived, surfaced now.
            arrived = fact.received_at.astimezone(self.tz).date()
            return _Plan(
                _key_for(fact), _title(fact), arrived, now, "needs_review", False
            )
        remind_at = compute_remind_at(
            fact.due_date, self.lead_days, self.time_of_day, self.tz
        )
        overdue = fact.due_date < today
        if fact.confidence != "high":
            state = "needs_review"
        elif overdue or remind_at <= now:
            state = "due"
        else:
            state = "scheduled"
        return _Plan(
            _key_for(fact), _title(fact), fact.due_date, remind_at, state, overdue
        )

    async def _drop_stale(
        self, session: AsyncSession, fact_id: UUID, keep_key: str | None
    ) -> None:
        """Delete reminders this fact created under a key it no longer has."""
        stmt = delete(ReminderRecord).where(ReminderRecord.fact_id == fact_id)
        if keep_key is not None:
            stmt = stmt.where(ReminderRecord.dedupe_key != keep_key)
        await session.execute(stmt.execution_options(synchronize_session="fetch"))

    async def _upsert(self, session: AsyncSession, fact_id: UUID, p: _Plan) -> UUID:
        """``INSERT … ON CONFLICT (dedupe_key) DO UPDATE``; returns the row id.

        Done in SQL rather than read-then-write so two emails for the same bill
        planned concurrently can't both insert. ``fact_id`` is not updated, so
        the reminder keeps citing the first email; user-owned states survive.
        """
        stmt = insert(ReminderRecord).values(
            fact_id=fact_id,
            dedupe_key=p.key,
            title=p.title,
            due_date=p.due_date,
            remind_at=p.remind_at,
            state=p.state,
            overdue=p.overdue,
        )
        keep_user_state = case(
            (ReminderRecord.state.in_(USER_OWNED_STATES), ReminderRecord.state),
            else_=stmt.excluded.state,
        )
        upsert = stmt.on_conflict_do_update(
            constraint="uq_reminders_dedupe_key",
            set_={
                "title": stmt.excluded.title,
                "due_date": stmt.excluded.due_date,
                "remind_at": stmt.excluded.remind_at,
                "overdue": stmt.excluded.overdue,
                "state": keep_user_state,
                "updated_at": func.now(),  # Core upsert skips the ORM onupdate
            },
        ).returning(ReminderRecord.id)
        return (await session.execute(upsert)).scalar_one()


def _key_for(fact: EmailFactRecord) -> str:
    """Content key when all four fields exist, else a per-fact key."""
    if fact.payee and fact.amount is not None and fact.currency and fact.due_date:
        return dedupe_key(fact.payee, fact.amount, fact.currency, fact.due_date)
    return f"fact:{fact.id}"


def _title(fact: EmailFactRecord) -> str:
    """Human title, e.g. ``Southbank Energy: AUD 184.20 due 18 Dec 2026 (autopay)``."""
    payee = fact.payee or "Unknown payee"
    money = (
        f"{fact.currency or ''} {fact.amount:.2f}".strip()
        if fact.amount is not None
        else ""
    )
    head = f"{payee}: {money}" if money else payee
    when = (
        f"due {fact.due_date:%d %b %Y}"
        if fact.due_date
        else "no due date, check the email"
    )
    label = " (autopay)" if fact.is_autopay else ""
    return f"{head} {when}{label}"
