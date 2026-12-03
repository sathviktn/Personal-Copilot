"""User-ownership stamps shared by ``email_facts`` and ``reminders`` (#145).

The proactive pipeline has two *machine* writers: ``save_fact`` upserts a
fact every time a message is extracted, and ``ReminderPlanner`` upserts the
reminder derived from it. Both run again whenever Gmail re-delivers a
message (the full-sync fallback re-fetches the whole lookback window), so
without a marker they overwrite whatever the user did in between: a
corrected amount goes back to the extractor's reading and a confirmed
reminder returns to ``needs_review``.

Load-bearing decisions:

* **Two nullable timestamps, on both tables.** ``PATCH /reminders/{id}``
  sets ``user_confirmed_at`` on ``confirm`` and ``user_edited_at`` on
  ``edit``, on the reminder *and* on the fact it cites, in one transaction.
  A row with either stamp is **user-owned**. Timestamps rather than
  booleans because "when did I confirm this" is free to record and useful
  to show; two columns rather than one because an edited-but-unconfirmed
  reminder is still ``needs_review`` and the two facts are different.
* **Each row guards itself.** The stamp lives on the row a machine writer
  would overwrite, so the guard is a predicate inside that writer's own
  ``INSERT … ON CONFLICT DO UPDATE … WHERE`` and is evaluated against the
  row version Postgres has just locked. A stamp on the *other* table would
  need a sub-select, which reads the statement's older snapshot and could
  miss a confirm that committed a moment earlier.
* **Ownership is wholesale and one-way.** A user-owned fact is frozen (see
  ``save_fact``) and a user-owned reminder is never rewritten, demoted or
  deleted by the planner (see ``ReminderPlanner``). Nothing clears a
  stamp; only deleting the row (Disconnect Gmail) removes it.

Rows the user never touched carry ``NULL`` in both columns and keep being
refreshed by re-extraction exactly as before.

Schema is owned by Alembic (revision ``0003_user_ownership_stamps``).
"""

from datetime import datetime

from sqlalchemy import ColumnElement, DateTime, or_
from sqlalchemy.orm import Mapped, mapped_column


class UserOwnedMixin:
    """Adds the two ownership stamps and the SQL predicate that reads them."""

    # Set by PATCH /reminders/{id} action "confirm": the user vouched for
    # the extracted values as they stand.
    user_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set by action "edit": payee/amount/currency/due_date now hold what the
    # user typed, not what the model read.
    user_edited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @classmethod
    def user_owned(cls) -> ColumnElement[bool]:
        """SQL predicate: the user has confirmed or edited this row.

        Negate it (``~Model.user_owned()``) for "a machine writer may still
        update this row". Inside ``ON CONFLICT DO UPDATE … WHERE`` the
        columns resolve to the existing row, which is what we want.
        """
        return or_(cls.user_confirmed_at.is_not(None), cls.user_edited_at.is_not(None))
