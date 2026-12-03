"""ORM model for the Gmail incremental-sync cursor (ADR-009, #71).

The proactive layer polls Gmail with ``users.history.list`` starting from
the last ``historyId`` it saw. That cursor, plus the timestamps and
status the ``/gmail/status`` endpoint reports, is the only sync state
the app keeps — it is what prevents re-processing mail, so it has to
survive restarts and therefore lives in Postgres rather than memory.

Design notes:

* **Singleton row.** The app is single-user with one Gmail account
  (Phase 1 rule 10 still holds), so the table holds exactly one row with
  ``id = 1``, enforced by a CHECK constraint. Services ``INSERT … ON
  CONFLICT`` / ``UPDATE WHERE id = 1`` rather than inventing a key.
* ``status`` is text + CHECK (``idle | syncing | error``), not a Postgres
  enum, so adding a state is a one-line migration (design doc).
* Timestamps are timezone-aware UTC, like every other model.

Schema is owned by Alembic (revision ``0002_proactive_tables``); the
drift test keeps this class and the migration identical.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, SmallInteger, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

#: Allowed values for ``GmailSyncStateRecord.status``.
SYNC_STATUSES: tuple[str, ...] = ("idle", "syncing", "error")

#: The one and only primary key value; see the module docstring.
SINGLETON_ID = 1


class GmailSyncStateRecord(Base):
    """The single row describing where the Gmail sync is up to."""

    __tablename__ = "gmail_sync_state"
    __table_args__ = (
        CheckConstraint(f"id = {SINGLETON_ID}", name="ck_gmail_sync_state_singleton"),
        CheckConstraint(
            "status IN ('idle', 'syncing', 'error')",
            name="ck_gmail_sync_state_status",
        ),
    )

    # Always 1 — both the Python default and the server default agree so
    # ``INSERT … DEFAULT VALUES`` and ``GmailSyncStateRecord()`` both work.
    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=SINGLETON_ID,
        server_default=str(SINGLETON_ID),
        autoincrement=False,
    )

    # Gmail ``historyId`` of the newest processed message; None until the
    # first full sync completes. Text because Gmail documents it as an
    # opaque string (it is numeric today, but that is not a contract).
    history_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    last_full_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_partial_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # "idle" | "syncing" | "error" (see SYNC_STATUSES).
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="idle", server_default="idle"
    )

    # Most recent sync failure, surfaced by ``/gmail/status``; cleared on
    # the next successful sync.
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
