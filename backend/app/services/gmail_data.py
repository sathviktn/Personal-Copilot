"""Delete every Gmail-derived database row — the DB half of ``DELETE /gmail`` (#82).

ADR-009 promises one action that leaves *zero* Gmail-derived rows behind.
In M5 those rows live in three tables:

* ``email_facts`` where ``source = 'gmail'`` — deleted explicitly;
* ``reminders`` — never deleted directly: ``fact_id`` is
  ``ON DELETE CASCADE`` (see :mod:`app.models.reminder`), so Postgres
  removes them in the same statement as their fact. They are *counted*
  first so the API can tell the user how many went;
* ``gmail_sync_state`` — the singleton cursor row.

All three run in one transaction: either every row goes or none does, so
a failure can never leave reminders pointing at a half-purged dataset.
The token file and Google-side revocation are handled separately by
:class:`app.services.gmail_auth.GmailAuthService`; this module only
touches Postgres, which keeps it testable against a real database.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.models.email_fact import EmailFactRecord
from app.models.gmail_sync_state import GmailSyncStateRecord
from app.models.reminder import ReminderRecord

#: ``email_facts.source`` value for Gmail-derived facts.
GMAIL_SOURCE = "gmail"


@dataclass(frozen=True)
class PurgeResult:
    """How many Gmail-derived rows :func:`purge_gmail_data` removed."""

    facts_deleted: int
    reminders_deleted: int
    sync_state_deleted: bool


def _rowcount(result: Any) -> int:
    """Rows affected by a DML statement (``CursorResult.rowcount``)."""
    assert isinstance(result, CursorResult)
    return int(result.rowcount)


async def purge_gmail_data(
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> PurgeResult:
    """Delete Gmail facts (reminders cascade) and the sync-state row atomically.

    Args:
        session_factory: Where to run it; the app's default in production.

    Returns:
        Counts of what was removed, for the ``DELETE /gmail`` response.
    """
    gmail_fact_ids = select(EmailFactRecord.id).where(
        EmailFactRecord.source == GMAIL_SOURCE
    )
    async with session_factory() as session, session.begin():
        # Count first: after the cascade there is nothing left to count.
        reminders = (
            await session.execute(
                select(func.count())
                .select_from(ReminderRecord)
                .where(ReminderRecord.fact_id.in_(gmail_fact_ids))
            )
        ).scalar_one()
        facts = await session.execute(
            delete(EmailFactRecord).where(EmailFactRecord.source == GMAIL_SOURCE)
        )
        sync_state = await session.execute(delete(GmailSyncStateRecord))
    return PurgeResult(
        facts_deleted=_rowcount(facts),
        reminders_deleted=int(reminders),
        sync_state_deleted=_rowcount(sync_state) > 0,
    )
