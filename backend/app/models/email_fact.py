"""ORM model for a structured fact extracted from one email (ADR-009, #71).

An ``email_facts`` row is the local LLM's *validated* reading of one
message: "this is a bill from <payee> for <amount> due <date>", plus the
verbatim ``evidence`` sentence that grounds it. It is the citation a
reminder shows the user, in the same spirit as a chat answer's sources.

Design notes:

* **Privacy.** Only identifiers, headers, the extracted fields and a
  short evidence quote are stored. Full bodies are processed in memory
  and never persisted (ADR-009 "What is stored").
* **One fact per message per kind** — ``UNIQUE (source, source_message_id,
  kind)``. Re-seeing a message after a full-sync fallback is therefore
  harmless, and a later fact *kind* (e.g. a receipt) for the same message
  gets its own row.
* ``confidence`` is the band computed by the deterministic validators
  (``high`` → scheduled reminder, ``low`` → needs review); the model's own
  ``model_confidence`` is advisory and CHECK-bounded to ``[0, 1]``.
* ``source`` defaults to ``'gmail'`` so "Disconnect Gmail & delete data"
  is ``DELETE FROM email_facts WHERE source = 'gmail'``; reminders go with
  it via ``ON DELETE CASCADE`` (see :mod:`app.models.reminder`).
* ``extractor_version`` records the prompt + model id so facts can be
  re-extracted when either changes.
* **User ownership (#145).** ``user_confirmed_at`` / ``user_edited_at``
  (from :class:`~app.models.ownership.UserOwnedMixin`) are set when the
  user confirms or edits the reminder built on this fact. A stamped fact
  is frozen: ``save_fact`` skips it, so a re-delivered message cannot
  replace the user's corrections. Any future bulk re-extraction must
  filter on ``NOT user_owned()`` for the same reason.

Schema is owned by Alembic (revisions ``0002_proactive_tables`` and
``0003_user_ownership_stamps``).
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    CHAR,
    REAL,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Numeric,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.ownership import UserOwnedMixin

if TYPE_CHECKING:  # circular import at runtime; string annotation below
    from app.models.reminder import ReminderRecord

#: Allowed values for ``EmailFactRecord.confidence``.
CONFIDENCE_BANDS: tuple[str, ...] = ("high", "low")


def _utcnow() -> datetime:
    """Timezone-aware now; column default kept in Python for testability."""
    return datetime.now(timezone.utc)


class EmailFactRecord(UserOwnedMixin, Base):
    """One validated fact (currently always ``kind='bill'``) from one email."""

    __tablename__ = "email_facts"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "source_message_id",
            "kind",
            name="uq_email_facts_source_message_kind",
        ),
        CheckConstraint(
            "confidence IN ('high', 'low')", name="ck_email_facts_confidence"
        ),
        CheckConstraint(
            "model_confidence IS NULL OR (model_confidence >= 0 "
            "AND model_confidence <= 1)",
            name="ck_email_facts_model_confidence",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    # Where the message came from. Only "gmail" exists in M5; kept a
    # column (not implied) so the delete-all-Gmail-data path is one WHERE.
    source: Mapped[str] = mapped_column(
        Text, nullable=False, default="gmail", server_default="gmail"
    )
    source_message_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_thread_id: Mapped[str] = mapped_column(Text, nullable=False)

    # Header fields shown alongside the evidence quote as the citation.
    sender: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    # Discriminator for the extracted record ("bill" today; more later).
    kind: Mapped[str] = mapped_column(Text, nullable=False)

    # Bill fields — nullable because other kinds (and low-confidence
    # bills with no explicit due date) leave them empty.
    payee: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    currency: Mapped[str | None] = mapped_column(CHAR(3), nullable=True)  # ISO 4217
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Autopay bills still get a reminder, labelled; paid receipts never do.
    is_autopay: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    is_paid_receipt: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    # Verbatim sentence(s) containing the amount / due date — the
    # grounding shown to the user. Never the whole body.
    evidence: Mapped[str] = mapped_column(Text, nullable=False)

    # "high" | "low" — computed by the deterministic validators.
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    # The model's self-reported confidence, advisory only.
    model_confidence: Mapped[float | None] = mapped_column(REAL, nullable=True)

    # Prompt + model identifier, e.g. "qwen3:14b/bill-v1".
    extractor_version: Mapped[str] = mapped_column(Text, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    reminders: Mapped[list["ReminderRecord"]] = relationship(
        back_populates="fact",
        cascade="all, delete-orphan",
        passive_deletes=True,  # let the DB's ON DELETE CASCADE do the work
    )
