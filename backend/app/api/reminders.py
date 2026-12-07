"""Reminders API: list bill reminders and act on them (#79, design doc §6).

``GET /reminders`` feeds the Upcoming panel (#80); ``PATCH /reminders/{id}``
is how the user drives their half of the reminder state machine.

Load-bearing decisions:

* **The transition table is data.** :data:`ALLOWED_FROM` lists, per action,
  the states it may start from; anything else is a 409 that names the
  action, the current state and the allowed states. ``done`` and
  ``dismissed`` are terminal. ``snooze`` needs a confirmed reminder, because
  the scheduler (#78) flips ``snoozed → due`` and must never skip review.
* **One timing rule.** ``confirm`` and ``edit`` call
  :meth:`ReminderPlanner.timing_for`, the same function the planner (#77)
  uses, so a user action can never schedule differently from the pipeline.
  The planner is a FastAPI dependency so tests inject a fixed clock.
* **Edits correct the fact.** Payee, amount and currency live on the
  ``email_facts`` row, not the reminder, so ``edit`` writes them there and
  then recomputes the reminder's title, ``dedupe_key``, ``remind_at`` and
  ``overdue`` with the planner's public helpers. An edit that turns this
  bill into one that already has a reminder hits ``uq_reminders_dedupe_key``
  and becomes a 409 instead of a duplicate.
* **Confirm and edit take ownership (#145).** Both stamp the reminder
  *and* its fact (``user_confirmed_at`` / ``user_edited_at``, see
  :mod:`app.models.ownership`) in the same transaction as the change
  itself. Those stamps are what stop a later re-extraction of the same
  email, or a duplicate notice for the same bill, from overwriting the
  correction or sending the reminder back to ``needs_review``. The time
  comes from the planner's clock, like every other "now" in this module.
  ``done``/``dismiss``/``snooze`` set no stamp: the state they write is
  already user-owned in the planner.
* **Row lock.** PATCH reads with ``SELECT … FOR UPDATE`` so the 60-second
  scheduler tick cannot flip the row between our state check and our write.

Plain routes with no auth, like the rest of this local single-user app.
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.email_fact import EmailFactRecord
from app.models.reminder import REMINDER_STATES, ReminderRecord
from app.models.schemas import (
    ReminderConfirmAction,
    ReminderDismissAction,
    ReminderDoneAction,
    ReminderEditAction,
    ReminderListResponse,
    ReminderOut,
    ReminderSnoozeAction,
    ReminderUpdateRequest,
)
from app.services.reminder_planner import (
    ReminderPlanner,
    Timing,
    fact_dedupe_key,
    fact_title,
)

logger = logging.getLogger(__name__)


def _require_gmail_enabled() -> None:
    """404 every reminder route while Gmail is off (#256).

    Reminders only come from Gmail, so with it off there is nothing to
    list and the UI no longer asks (it reads ``features`` from
    ``/health``). Checked per request, like ``/gmail/*``, so flipping the
    setting needs no other change.
    """
    if not settings.gmail_enabled:
        raise HTTPException(status_code=404, detail="Gmail integration is disabled")


router = APIRouter(dependencies=[Depends(_require_gmail_enabled)])

#: States a reminder is "open" in, i.e. not yet handled by the user.
OPEN_STATES = frozenset({"needs_review", "scheduled", "due", "snoozed"})

#: action → states it may be applied in. Everything else is a 409.
ALLOWED_FROM: dict[str, frozenset[str]] = {
    "confirm": frozenset({"needs_review"}),
    "edit": OPEN_STATES,
    "done": OPEN_STATES,
    "dismiss": OPEN_STATES,
    "snooze": frozenset({"scheduled", "due", "snoozed"}),  # re-snooze allowed
}

#: What ``GET /reminders`` shows when no ``state`` filter is given.
DEFAULT_LIST_STATES = tuple(s for s in REMINDER_STATES if s != "dismissed")

_EDITABLE_FACT_FIELDS = ("payee", "amount", "currency", "due_date")


def get_planner() -> ReminderPlanner:
    """Planner built from app settings; overridden in tests to fix the clock."""
    return ReminderPlanner()


def _parse_states(raw: list[str] | None) -> list[str]:
    """Accept ``?state=a&state=b`` and ``?state=a,b``; unknown names are 422."""
    if not raw:
        return list(DEFAULT_LIST_STATES)
    states = [part.strip() for item in raw for part in item.split(",")]
    states = [s for s in states if s]
    unknown = sorted(set(states) - set(REMINDER_STATES))
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown reminder state(s): {', '.join(unknown)}. "
            f"Expected any of: {', '.join(REMINDER_STATES)}",
        )
    return states


def _to_out(reminder: ReminderRecord, fact: EmailFactRecord) -> ReminderOut:
    """Join a reminder with its fact into the API shape."""
    return ReminderOut(
        id=reminder.id,
        fact_id=fact.id,
        title=reminder.title,
        state=reminder.state,  # type: ignore[arg-type]  # CHECK-constrained text
        due_date=reminder.due_date,
        remind_at=reminder.remind_at,
        snooze_until=reminder.snooze_until,
        overdue=reminder.overdue,
        is_autopay=fact.is_autopay,
        payee=fact.payee,
        amount=fact.amount,
        currency=fact.currency,
        confidence=fact.confidence,  # type: ignore[arg-type]  # CHECK high|low
        evidence=fact.evidence,
        sender=fact.sender,
        subject=fact.subject,
        received_at=fact.received_at,
        gmail_message_id=fact.source_message_id,
        gmail_thread_id=fact.source_thread_id,
        user_confirmed_at=reminder.user_confirmed_at,
        user_edited_at=reminder.user_edited_at,
        created_at=reminder.created_at,
        updated_at=reminder.updated_at,
    )


@router.get("/reminders", response_model=ReminderListResponse)
async def list_reminders(
    state: Annotated[
        list[str] | None,
        Query(description="Filter by state; repeat or comma-separate."),
    ] = None,
) -> ReminderListResponse:
    """List reminders with their facts, soonest ``remind_at`` first.

    Without ``state`` every reminder except ``dismissed`` is returned.
    """
    states = _parse_states(state)
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(ReminderRecord, EmailFactRecord)
                .join(EmailFactRecord, ReminderRecord.fact_id == EmailFactRecord.id)
                .where(ReminderRecord.state.in_(states))
                .order_by(ReminderRecord.remind_at, ReminderRecord.id)
            )
        ).all()
    return ReminderListResponse(reminders=[_to_out(r, f) for r, f in rows])


async def _load_for_update(
    session: AsyncSession, reminder_id: UUID
) -> tuple[ReminderRecord, EmailFactRecord]:
    """Lock and load one reminder with its fact, or raise 404."""
    row = (
        await session.execute(
            select(ReminderRecord, EmailFactRecord)
            .join(EmailFactRecord, ReminderRecord.fact_id == EmailFactRecord.id)
            .where(ReminderRecord.id == reminder_id)
            .with_for_update()
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Reminder not found")
    return row[0], row[1]


def _check_transition(action: str, state: str) -> None:
    """Raise 409 when ``action`` may not be applied to a reminder in ``state``."""
    allowed = ALLOWED_FROM[action]
    if state not in allowed:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot {action} a reminder that is '{state}'; "
            f"{action} is allowed from: {', '.join(sorted(allowed))}",
        )


def _retime(reminder: ReminderRecord, timing: Timing, *, set_state: bool) -> None:
    """Copy planner timing onto the row; ``set_state`` for confirmed reminders."""
    reminder.remind_at = timing.remind_at
    reminder.overdue = timing.overdue
    if set_state:
        reminder.state = timing.state


def _confirm(
    reminder: ReminderRecord, fact: EmailFactRecord, planner: ReminderPlanner
) -> None:
    """``needs_review → scheduled | due``; a bill with no due date can't be."""
    if fact.due_date is None:
        raise HTTPException(
            status_code=409,
            detail="Cannot confirm a reminder without a due date; "
            "set one with action 'edit' first",
        )
    reminder.due_date = fact.due_date
    _retime(reminder, planner.timing_for(fact.due_date), set_state=True)
    reminder.user_confirmed_at = fact.user_confirmed_at = planner.clock()


def _edit(
    reminder: ReminderRecord,
    fact: EmailFactRecord,
    edit: ReminderEditAction,
    planner: ReminderPlanner,
) -> None:
    """Correct the fact, then re-derive title, key and timing from it.

    ``scheduled``/``due`` are re-evaluated (a pushed-out date goes back to
    ``scheduled``); ``needs_review`` and ``snoozed`` keep their state.
    """
    for field in _EDITABLE_FACT_FIELDS:
        value = getattr(edit, field)
        if value is not None:
            setattr(fact, field, value)
    # From here the fact holds user-typed values: freeze it and the reminder
    # against re-extraction (#145).
    reminder.user_edited_at = fact.user_edited_at = planner.clock()
    reminder.title = fact_title(fact)
    reminder.dedupe_key = fact_dedupe_key(fact)
    if fact.due_date is not None:
        reminder.due_date = fact.due_date
        set_state = reminder.state in ("scheduled", "due")
        _retime(reminder, planner.timing_for(fact.due_date), set_state=set_state)


def _snooze(
    reminder: ReminderRecord, snooze: ReminderSnoozeAction, planner: ReminderPlanner
) -> None:
    """Hide until ``snooze_until``, which must be strictly in the future."""
    if snooze.snooze_until <= planner.clock():
        raise HTTPException(
            status_code=422, detail="snooze_until must be in the future"
        )
    reminder.state = "snoozed"
    reminder.snooze_until = snooze.snooze_until


def _close(reminder: ReminderRecord, state: str) -> None:
    """Terminal ``done``/``dismissed``; a pending snooze no longer applies."""
    reminder.state = state
    reminder.snooze_until = None


def _apply(
    req: ReminderUpdateRequest,
    reminder: ReminderRecord,
    fact: EmailFactRecord,
    planner: ReminderPlanner,
) -> None:
    """Dispatch one validated PATCH body to its handler."""
    match req:
        case ReminderConfirmAction():
            _confirm(reminder, fact, planner)
        case ReminderEditAction():
            _edit(reminder, fact, req, planner)
        case ReminderSnoozeAction():
            _snooze(reminder, req, planner)
        case ReminderDoneAction():
            _close(reminder, "done")
        case ReminderDismissAction():
            _close(reminder, "dismissed")


async def _flush_or_409(session: AsyncSession) -> None:
    """Flush; an edit colliding with another reminder's bill becomes a 409."""
    try:
        await session.flush()
    except IntegrityError as exc:
        if "uq_reminders_dedupe_key" not in str(exc.orig):
            raise
        raise HTTPException(
            status_code=409,
            detail="A reminder for this bill already exists "
            "(same payee, amount, currency and due date)",
        ) from exc


@router.patch("/reminders/{reminder_id}", response_model=ReminderOut)
async def update_reminder(
    reminder_id: UUID,
    req: Annotated[ReminderUpdateRequest, Body()],
    planner: Annotated[ReminderPlanner, Depends(get_planner)],
) -> ReminderOut:
    """Apply one user action (confirm/edit/done/dismiss/snooze) to a reminder.

    Returns the updated reminder. 404 for an unknown id, 409 for a
    transition the state machine forbids (or an edit onto an existing
    bill), 422 for a malformed body or a snooze time not in the future.
    """
    async with AsyncSessionLocal() as session:
        reminder, fact = await _load_for_update(session, reminder_id)
        _check_transition(req.action, reminder.state)
        _apply(req, reminder, fact, planner)
        await _flush_or_409(session)
        await session.refresh(reminder)
        await session.refresh(fact)
        out = _to_out(reminder, fact)
        await session.commit()
    logger.info("reminder %s: %s → %s", reminder_id, req.action, out.state)
    return out
