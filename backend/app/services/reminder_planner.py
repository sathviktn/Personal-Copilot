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
* **A user-owned reminder is not the planner's any more (#145).** When the
  user confirms or edits a reminder the API stamps it
  (``user_confirmed_at`` / ``user_edited_at``, see
  :mod:`app.models.ownership`). From then on the planner changes nothing
  on that row: no demotion to ``needs_review``, no refreshed title or
  ``remind_at``, no delete-and-replace. Two code paths enforce it, because
  a stamped row can be reached two ways. Planning the reminder's *own*
  fact again (the same message re-delivered by a full sync) returns the
  row before any decision is made. Planning a *different* fact that
  dedupes onto it (a final notice for the same bill) reaches the upsert,
  whose ``DO UPDATE … WHERE`` skips stamped rows inside the same
  statement that would have overwritten them. ``scheduled → due`` still
  happens: that flip belongs to the scheduler tick, not to planning.
  This is a different axis from the user-owned *states* above, where a
  duplicate may still refresh the fields of a ``done`` row.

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

from sqlalchemy import ColumnElement, case, delete, func, select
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
class Timing:
    """When a dated, confirmed bill should surface, and how it looks now.

    Shared by the planner and the Reminders API (#79) so "confirm" and
    "edit" apply exactly the timing rules the planner uses.

    Attributes:
        remind_at: UTC instant of ``REMINDER_TIME_OF_DAY`` local time,
            ``REMINDER_LEAD_DAYS`` before the due date.
        state: ``"due"`` if ``remind_at`` has passed or the bill is overdue,
            else ``"scheduled"``.
        overdue: The due date is before *today in* ``REMINDER_TIMEZONE``.
    """

    remind_at: datetime
    state: str
    overdue: bool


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
            A reminder the user has confirmed or edited is returned unchanged.
        """
        fact = await session.get(EmailFactRecord, fact_id)
        if fact is None:
            return None
        owned = await self._user_owned_reminder(session, fact.id)
        if owned is not None:
            logger.info("reminder %s is user-owned; not re-planned", owned.id)
            return owned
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

    async def _user_owned_reminder(
        self, session: AsyncSession, fact_id: UUID
    ) -> ReminderRecord | None:
        """The reminder of this fact that the user confirmed or edited, if any.

        Checked before the receipt and stale-key branches so neither can
        delete a row the user owns, whatever happened to the fact since.
        """
        stmt = (
            select(ReminderRecord)
            .where(ReminderRecord.fact_id == fact_id, ReminderRecord.user_owned())
            .execution_options(populate_existing=True)
        )
        return (await session.execute(stmt)).scalars().first()

    def _decide(self, fact: EmailFactRecord) -> _Plan:
        """Pick key, dates and state for a (non-receipt) fact."""
        if fact.due_date is None:
            now = self.clock()
            # Placeholder values keep NOT NULL columns and the Upcoming sort
            # meaningful: the local day the email arrived, surfaced now.
            arrived = fact.received_at.astimezone(self.tz).date()
            return _Plan(
                fact_dedupe_key(fact),
                fact_title(fact),
                arrived,
                now,
                "needs_review",
                False,
            )
        timing = self.timing_for(fact.due_date)
        # Low-confidence facts wait for the user; timing is still computed so
        # the row sorts by its real reminder time in the Upcoming panel.
        state = timing.state if fact.confidence == "high" else "needs_review"
        return _Plan(
            fact_dedupe_key(fact),
            fact_title(fact),
            fact.due_date,
            timing.remind_at,
            state,
            timing.overdue,
        )

    def timing_for(self, due_date: date) -> Timing:
        """Apply the global timing rule (decision 4) to ``due_date`` at "now".

        Returns:
            The UTC ``remind_at``, whether the bill is overdue (by the *local*
            date), and the state a confirmed reminder should be in right now.
        """
        now = self.clock()
        remind_at = compute_remind_at(
            due_date, self.lead_days, self.time_of_day, self.tz
        )
        overdue = due_date < now.astimezone(self.tz).date()
        state = "due" if overdue or remind_at <= now else "scheduled"
        return Timing(remind_at, state, overdue)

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
        A row the user confirmed or edited is skipped by the ``WHERE`` (#145),
        which Postgres evaluates on the conflicting row while it is locked.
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
        upsert = stmt.on_conflict_do_update(
            constraint="uq_reminders_dedupe_key",
            set_={
                "title": stmt.excluded.title,
                "due_date": stmt.excluded.due_date,
                "remind_at": stmt.excluded.remind_at,
                "overdue": stmt.excluded.overdue,
                "state": _keep_user_state(stmt.excluded.state),
                "updated_at": func.now(),  # Core upsert skips the ORM onupdate
            },
            where=~ReminderRecord.user_owned(),
        ).returning(ReminderRecord.id)
        reminder_id = (await session.execute(upsert)).scalar_one_or_none()
        if reminder_id is not None:
            return reminder_id
        # A skipped conflict returns no row: the user-owned reminder stands.
        by_key = select(ReminderRecord.id).where(ReminderRecord.dedupe_key == p.key)
        return (await session.execute(by_key)).scalar_one()


def _keep_user_state(planned: ColumnElement[str]) -> ColumnElement[str]:
    """SQL ``CASE``: keep ``done``/``dismissed``/``snoozed``, else take ``planned``."""
    return case(
        (ReminderRecord.state.in_(USER_OWNED_STATES), ReminderRecord.state),
        else_=planned,
    )


def fact_dedupe_key(fact: EmailFactRecord) -> str:
    """Content key when all four fields exist, else a per-fact ``fact:<uuid>`` key.

    Public because the Reminders API (#79) recomputes it after a user edit.
    """
    if fact.payee and fact.amount is not None and fact.currency and fact.due_date:
        return dedupe_key(fact.payee, fact.amount, fact.currency, fact.due_date)
    return f"fact:{fact.id}"


def fact_title(fact: EmailFactRecord) -> str:
    """Human title, e.g. ``Southbank Energy: AUD 184.20 due 18 Dec 2026 (autopay)``.

    Public because the Reminders API (#79) re-titles a reminder after an edit.
    """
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
