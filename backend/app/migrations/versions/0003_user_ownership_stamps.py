"""User-ownership stamps on email_facts and reminders (#145).

Revision ID: 0003_user_ownership_stamps
Revises: 0002_proactive_tables
Create Date: 2026-12-03

Adds ``user_confirmed_at`` and ``user_edited_at`` (``timestamptz``, NULL)
to both proactive tables. ``PATCH /reminders/{id}`` sets them on
``confirm`` / ``edit``; ``save_fact`` and ``ReminderPlanner`` then leave a
stamped row alone, so re-extracting a message (full-sync fallback) can no
longer overwrite a user's correction or re-open a confirmed reminder. See
``app/models/ownership.py`` for the design.

Purely additive: nullable columns with no default, so existing rows read
as "never touched by the user" and Postgres adds them without rewriting
the tables. No backfill is possible (earlier confirms/edits left no
trace), which is the bug this revision closes going forward. The
downgrade drops the four columns and loses only the stamps.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_user_ownership_stamps"
down_revision: Union[str, Sequence[str], None] = "0002_proactive_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: Tables that carry the stamps (``UserOwnedMixin`` in the ORM).
_TABLES = ("email_facts", "reminders")
_COLUMNS = ("user_confirmed_at", "user_edited_at")


def upgrade() -> None:
    """Add both nullable stamps to both tables."""
    for table in _TABLES:
        for column in _COLUMNS:
            op.add_column(
                table, sa.Column(column, sa.DateTime(timezone=True), nullable=True)
            )


def downgrade() -> None:
    """Drop the stamps; rows and every other column are untouched."""
    for table in _TABLES:
        for column in reversed(_COLUMNS):
            op.drop_column(table, column)
