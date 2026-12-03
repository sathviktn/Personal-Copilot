"""Tests for the Gmail data purge behind ``DELETE /gmail`` (#82).

Real Postgres (``require_db``): the point of the test is that the
``ON DELETE CASCADE`` from ``email_facts`` to ``reminders`` and the
singleton ``gmail_sync_state`` row are actually gone, which a mock
cannot prove. ADR-009's privacy table promises "zero rows remain".
"""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.email_fact import EmailFactRecord
from app.models.gmail_sync_state import GmailSyncStateRecord
from app.models.reminder import ReminderRecord
from app.services.gmail_data import PurgeResult, purge_gmail_data

NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)


def make_fact(source: str = "gmail") -> EmailFactRecord:
    """A minimal valid fact; unique message id so tests never collide."""
    return EmailFactRecord(
        source=source,
        source_message_id=f"msg-purge-{uuid4()}",
        source_thread_id="thr-purge",
        sender="billing@example.com.au",
        subject="Your bill",
        received_at=NOW - timedelta(days=1),
        kind="bill",
        payee="Southbank Energy",
        amount=Decimal("184.20"),
        currency="AUD",
        due_date=date(2026, 12, 18),
        evidence="Total amount due: $184.20",
        confidence="high",
        extractor_version="test/bill-00000000",
    )


def make_reminder(fact_id) -> ReminderRecord:
    """One scheduled reminder hanging off ``fact_id``."""
    return ReminderRecord(
        fact_id=fact_id,
        dedupe_key=f"purge:{uuid4()}",
        title="Southbank Energy — AUD 184.20 due 18 Dec",
        due_date=date(2026, 12, 18),
        remind_at=NOW,
        state="scheduled",
    )


async def seed_gmail_rows(
    sessions: async_sessionmaker[AsyncSession],
    *,
    facts: int,
    reminders_per_fact: int,
) -> None:
    """Store facts, their reminders, and the sync-state singleton row."""
    async with sessions() as session, session.begin():
        for _ in range(facts):
            fact = make_fact()
            session.add(fact)
            await session.flush()
            for _ in range(reminders_per_fact):
                session.add(make_reminder(fact.id))
        await session.merge(GmailSyncStateRecord(id=1, history_id="900", status="idle"))


async def count(sessions: async_sessionmaker[AsyncSession], model) -> int:
    """Row count of ``model``'s table."""
    async with sessions() as session:
        return int(
            (
                await session.execute(select(func.count()).select_from(model))
            ).scalar_one()
        )


@pytest.fixture
async def sessions(require_db) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Test-DB session factory, with every Gmail-derived row wiped around the test."""
    from app.core.database import AsyncSessionLocal

    await purge_gmail_data(AsyncSessionLocal)
    yield AsyncSessionLocal
    await purge_gmail_data(AsyncSessionLocal)


async def test_purge_leaves_zero_gmail_rows_and_reports_counts(sessions) -> None:
    await seed_gmail_rows(sessions, facts=2, reminders_per_fact=2)

    result = await purge_gmail_data(sessions)

    assert result == PurgeResult(
        facts_deleted=2, reminders_deleted=4, sync_state_deleted=True
    )
    assert await count(sessions, EmailFactRecord) == 0
    assert await count(sessions, ReminderRecord) == 0  # via ON DELETE CASCADE
    assert await count(sessions, GmailSyncStateRecord) == 0


async def test_purge_on_an_empty_database_is_a_noop(sessions) -> None:
    result = await purge_gmail_data(sessions)

    assert result == PurgeResult(
        facts_deleted=0, reminders_deleted=0, sync_state_deleted=False
    )


async def test_purge_only_touches_gmail_sourced_facts(sessions) -> None:
    """``source`` exists so a future non-Gmail fact survives a Gmail disconnect."""
    async with sessions() as session, session.begin():
        other = make_fact(source="outlook")
        session.add(other)
    await seed_gmail_rows(sessions, facts=1, reminders_per_fact=1)

    result = await purge_gmail_data(sessions)

    assert result.facts_deleted == 1
    assert result.reminders_deleted == 1
    async with sessions() as session:
        remaining = (await session.execute(select(EmailFactRecord.source))).scalars()
        assert list(remaining) == ["outlook"]
    async with sessions() as session, session.begin():
        await session.delete(await session.get(EmailFactRecord, other.id))
