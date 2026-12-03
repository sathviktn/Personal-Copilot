"""ORM model for a reminder planned from an email fact (ADR-009, #71).

A reminder is the user-facing object in the "Upcoming" panel: a title,
a due date, the instant it should surface (``remind_at``), and a state
machine the scheduler and the user both drive.

Design notes:

* **State machine** — ``needs_review | scheduled | due | done |
  dismissed | snoozed``, enforced by a CHECK constraint on a text column
  (not a Postgres enum) so adding a state is a one-line migration. The
  60-second scheduler tick flips ``scheduled → due`` when ``remind_at <=
  now()`` and ``snoozed → due`` when ``snooze_until <= now()``; the
  ``(state, remind_at)`` index serves exactly that query.
* **Dedupe across messages** — ``dedupe_key`` (sha256 of normalised
  payee | amount | currency | due_date) is UNIQUE so a bill, its
  "reminder" email and its "final notice" collapse into one reminder.
* **Cascade from the fact** — ``fact_id`` is ``ON DELETE CASCADE`` so
  deleting Gmail-derived facts removes reminders in the same statement.
* ``remind_at`` is computed in ``Australia/Melbourne`` and stored as UTC
  (``timestamptz``), consistent with every other timestamp.
* **User ownership (#145).** ``user_confirmed_at`` / ``user_edited_at``
  (from :class:`~app.models.ownership.UserOwnedMixin`) record that the
  user confirmed or edited this reminder. The planner never rewrites,
  demotes or deletes a stamped row, so a re-delivered or duplicate email
  cannot send it back to ``needs_review``. This is separate from the
  user-owned *states* (``done | dismissed | snoozed``): a confirmed
  reminder is still ``scheduled``/``due`` and still flipped by the
  scheduler tick.

Schema is owned by Alembic (revisions ``0002_proactive_tables`` and
``0003_user_ownership_stamps``).
"""

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.email_fact import EmailFactRecord
from app.models.ownership import UserOwnedMixin

#: Allowed values for ``ReminderRecord.state``.
REMINDER_STATES: tuple[str, ...] = (
    "needs_review",
    "scheduled",
    "due",
    "done",
    "dismissed",
    "snoozed",
)


def _utcnow() -> datetime:
    """Timezone-aware now; column default kept in Python for testability."""
    return datetime.now(timezone.utc)


class ReminderRecord(UserOwnedMixin, Base):
    """One reminder in the Upcoming panel, planned from an ``EmailFactRecord``."""

    __tablename__ = "reminders"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_reminders_dedupe_key"),
        CheckConstraint(
            "state IN ('needs_review', 'scheduled', 'due', 'done', "
            "'dismissed', 'snoozed')",
            name="ck_reminders_state",
        ),
        # The scheduler tick: WHERE state = 'scheduled' AND remind_at <= now().
        Index("ix_reminders_state_remind_at", "state", "remind_at"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    fact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("email_facts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # sha256(normalised payee | amount | currency | due_date); see module docstring.
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)

    title: Mapped[str] = mapped_column(Text, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    # One of REMINDER_STATES; the CHECK constraint is the source of truth.
    state: Mapped[str] = mapped_column(Text, nullable=False)
    snooze_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Set when the due date had already passed at planning time, so the
    # reminder is shown as overdue rather than silently dropped.
    overdue: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    fact: Mapped[EmailFactRecord] = relationship(back_populates="reminders")
