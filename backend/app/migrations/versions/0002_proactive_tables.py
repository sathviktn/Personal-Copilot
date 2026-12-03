"""Proactive layer: gmail_sync_state, email_facts, reminders (ADR-009, #71).

Revision ID: 0002_proactive_tables
Revises: 0001_baseline
Create Date: 2026-12-03

First ordinary (non-idempotent) revision after the adopting baseline. It
creates the three tables of the proactive assistant exactly as sketched
in ``docs/proactive-assistant.md``:

* ``gmail_sync_state`` — singleton sync cursor (``CHECK (id = 1)``).
* ``email_facts`` — one validated fact per message × kind
  (``UNIQUE (source, source_message_id, kind)``), with CHECKs on the
  ``confidence`` band and the ``[0, 1]`` ``model_confidence`` range.
* ``reminders`` — ``dedupe_key`` UNIQUE, ``fact_id`` ``ON DELETE
  CASCADE`` (so deleting Gmail data is one statement), a CHECK on
  ``state``, and the ``(state, remind_at)`` index the scheduler tick uses.

Constraints are all *named* so the ORM models can declare the same names
and ``tests/test_migrations.py`` (``compare_metadata``) proves the two
agree. The downgrade drops the three tables (reminders first, for the FK)
and leaves nothing else behind.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_proactive_tables"
down_revision: Union[str, Sequence[str], None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_gmail_sync_state() -> None:
    """Singleton row holding the Gmail ``historyId`` cursor and sync status."""
    op.create_table(
        "gmail_sync_state",
        sa.Column("id", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("history_id", sa.Text(), nullable=True),
        sa.Column("last_full_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_partial_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), server_default="idle", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_gmail_sync_state_singleton"),
        sa.CheckConstraint(
            "status IN ('idle', 'syncing', 'error')",
            name="ck_gmail_sync_state_status",
        ),
        sa.PrimaryKeyConstraint("id", name="gmail_sync_state_pkey"),
    )


def _create_email_facts() -> None:
    """One validated extraction per message × kind, with its evidence quote."""
    op.create_table(
        "email_facts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.Text(), server_default="gmail", nullable=False),
        sa.Column("source_message_id", sa.Text(), nullable=False),
        sa.Column("source_thread_id", sa.Text(), nullable=False),
        sa.Column("sender", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payee", sa.Text(), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency", sa.CHAR(3), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column(
            "is_autopay", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "is_paid_receipt",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("model_confidence", sa.REAL(), nullable=True),
        sa.Column("extractor_version", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "confidence IN ('high', 'low')", name="ck_email_facts_confidence"
        ),
        sa.CheckConstraint(
            "model_confidence IS NULL OR (model_confidence >= 0 "
            "AND model_confidence <= 1)",
            name="ck_email_facts_model_confidence",
        ),
        sa.PrimaryKeyConstraint("id", name="email_facts_pkey"),
        sa.UniqueConstraint(
            "source",
            "source_message_id",
            "kind",
            name="uq_email_facts_source_message_kind",
        ),
    )


def _create_reminders() -> None:
    """Reminders planned from facts; cascade-deleted with their fact."""
    op.create_table(
        "reminders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("fact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("remind_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("snooze_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("overdue", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "state IN ('needs_review', 'scheduled', 'due', 'done', "
            "'dismissed', 'snoozed')",
            name="ck_reminders_state",
        ),
        sa.ForeignKeyConstraint(
            ["fact_id"],
            ["email_facts.id"],
            name="reminders_fact_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="reminders_pkey"),
        sa.UniqueConstraint("dedupe_key", name="uq_reminders_dedupe_key"),
    )
    op.create_index("ix_reminders_fact_id", "reminders", ["fact_id"])
    # Scheduler tick: WHERE state = 'scheduled' AND remind_at <= now().
    op.create_index("ix_reminders_state_remind_at", "reminders", ["state", "remind_at"])


def upgrade() -> None:
    """Create the three proactive-layer tables."""
    _create_gmail_sync_state()
    _create_email_facts()
    _create_reminders()


def downgrade() -> None:
    """Drop the proactive-layer tables (children first). Indexes go with them."""
    op.drop_table("reminders")
    op.drop_table("email_facts")
    op.drop_table("gmail_sync_state")
