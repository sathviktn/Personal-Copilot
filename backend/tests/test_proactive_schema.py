"""Integration tests for the proactive-layer schema (#71, ADR-009).

Revision ``0002_proactive_tables`` adds ``gmail_sync_state``,
``email_facts`` and ``reminders`` on top of the #29 baseline. These tests
run against a throwaway database per test (the ``scratch_engine`` fixture
from ``test_migrations.py``) and prove the *database* enforces the design
doc's invariants — not just that the ORM declares them:

* one fact per ``(source, source_message_id, kind)`` and one reminder per
  ``dedupe_key`` (UNIQUE);
* deleting a fact deletes its reminders (``ON DELETE CASCADE``), which is
  what makes "Disconnect Gmail & delete data" a single statement;
* ``state`` / ``confidence`` / ``status`` are CHECK-constrained text, and
  ``model_confidence`` must lie in ``[0, 1]``;
* ``gmail_sync_state`` is a singleton row (``id = 1``);
* the ``(state, remind_at)`` index the scheduler tick relies on exists;
* upgrade → downgrade → upgrade round-trips cleanly, and the downgrade
  leaves no trace of the three tables.

The existing drift test (``test_fresh_database_upgrades_to_model_schema``)
keeps the ORM models and this revision in lock-step.
"""

from datetime import date, datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.test_migrations import (  # noqa: F401  (fixture re-export)
    _head_revision,
    _scalar,
    _schema_drift,
    scratch_engine,
)

PROACTIVE_TABLES = ("gmail_sync_state", "email_facts", "reminders")

# Minimal valid rows; tests override the field under test.
_FACT = {
    "id": None,
    "source": "gmail",
    "source_message_id": "msg-1",
    "source_thread_id": "thr-1",
    "sender": "billing@example.com",
    "subject": "Your bill is ready",
    "received_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
    "kind": "bill",
    "evidence": "Amount due $42.00 by 15 Dec 2026",
    "confidence": "high",
    "model_confidence": 0.9,
    "extractor_version": "qwen3:14b/v1",
}

_INSERT_FACT = text(
    "INSERT INTO email_facts (id, source, source_message_id, source_thread_id, "
    "sender, subject, received_at, kind, evidence, confidence, "
    "model_confidence, extractor_version) VALUES (:id, :source, "
    ":source_message_id, :source_thread_id, :sender, :subject, "
    ":received_at, :kind, :evidence, :confidence, "
    ":model_confidence, :extractor_version)"
)

_INSERT_REMINDER = text(
    "INSERT INTO reminders (id, fact_id, dedupe_key, title, due_date, remind_at, "
    "state) VALUES (:id, :fact_id, :dedupe_key, :title, :due_date, "
    ":remind_at, :state)"
)


def _fact(**overrides) -> dict:
    """Return a fresh fact row dict with a new id and ``overrides`` applied."""
    return {**_FACT, "id": uuid4(), **overrides}


def _reminder(fact_id, **overrides) -> dict:
    """Return a fresh reminder row dict pointing at ``fact_id``."""
    row = {
        "id": uuid4(),
        "fact_id": fact_id,
        "dedupe_key": f"key-{uuid4()}",
        "title": "Pay Example Energy $42.00",
        "due_date": date(2026, 12, 15),
        "remind_at": datetime(2026, 12, 13, 22, tzinfo=timezone.utc),
        "state": "scheduled",
    }
    return {**row, **overrides}


async def _tables(eng: AsyncEngine) -> set[str]:
    """Return the names of all tables in the public schema."""
    async with eng.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            )
        )
        return {r[0] for r in rows}


async def _downgrade(eng: AsyncEngine, revision: str) -> None:
    """Run ``alembic downgrade <revision>`` through the app's config."""
    from alembic import command

    from app.core.database import alembic_config

    def _run(sync_conn):
        cfg = alembic_config()
        cfg.attributes["connection"] = sync_conn
        command.downgrade(cfg, revision)

    async with eng.begin() as conn:
        await conn.run_sync(_run)


@pytest.fixture
async def migrated(scratch_engine) -> AsyncEngine:  # noqa: F811
    """A scratch database upgraded to head."""
    from app.core.database import run_migrations

    await run_migrations(scratch_engine)
    return scratch_engine


# --- upgrade / downgrade -----------------------------------------------------


async def test_upgrade_creates_proactive_tables(migrated) -> None:
    """Head creates the three tables and they match the ORM exactly."""
    assert set(PROACTIVE_TABLES) <= await _tables(migrated)
    assert await _schema_drift(migrated) == []


async def test_scheduler_index_exists(migrated) -> None:
    """The scheduler's ``WHERE state = … AND remind_at <= now()`` is indexed."""
    indexdef = await _scalar(
        migrated,
        "SELECT indexdef FROM pg_indexes "
        "WHERE indexname = 'ix_reminders_state_remind_at'",
    )
    assert indexdef is not None
    assert "(state, remind_at)" in indexdef


async def test_downgrade_leaves_no_trace_and_upgrade_round_trips(migrated) -> None:
    """upgrade → downgrade → upgrade: tables vanish fully, then return at head."""
    await _downgrade(migrated, "0001_baseline")

    assert not set(PROACTIVE_TABLES) & await _tables(migrated)
    # No orphaned indexes or constraints referring to the dropped tables.
    for table in PROACTIVE_TABLES:
        assert (
            await _scalar(
                migrated,
                f"SELECT count(*) FROM pg_indexes WHERE tablename = '{table}'",
            )
            == 0
        )
    assert (
        await _scalar(migrated, "SELECT version_num FROM alembic_version")
        == "0001_baseline"
    )
    # Baseline tables are untouched by the downgrade.
    assert {"chunks", "conversations", "messages", "sources"} <= await _tables(migrated)

    from app.core.database import run_migrations

    await run_migrations(migrated)

    assert set(PROACTIVE_TABLES) <= await _tables(migrated)
    assert (
        await _scalar(migrated, "SELECT version_num FROM alembic_version")
        == _head_revision()
    )
    assert await _schema_drift(migrated) == []


# --- email_facts --------------------------------------------------------------


async def test_email_fact_unique_per_message_and_kind(migrated) -> None:
    """A second 'bill' fact for the same Gmail message is rejected."""
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, _fact())

    with pytest.raises(IntegrityError, match="uq_email_facts_source_message_kind"):
        async with migrated.begin() as conn:
            await conn.execute(_INSERT_FACT, _fact())

    # Same message, different kind is a different fact — allowed.
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, _fact(kind="receipt"))
    assert await _scalar(migrated, "SELECT count(*) FROM email_facts") == 2


async def test_email_fact_defaults(migrated) -> None:
    """Column defaults from the design doc apply when columns are omitted."""
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, _fact())
    async with migrated.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT is_autopay, is_paid_receipt, created_at IS NOT NULL "
                    "FROM email_facts"
                )
            )
        ).one()
    assert tuple(row) == (False, False, True)


@pytest.mark.parametrize(
    ("column", "value"),
    [("confidence", "medium"), ("model_confidence", 1.5), ("model_confidence", -0.1)],
)
async def test_email_fact_check_constraints(migrated, column, value) -> None:
    """``confidence`` is high|low and ``model_confidence`` is within [0, 1]."""
    with pytest.raises(IntegrityError, match="ck_email_facts_"):
        async with migrated.begin() as conn:
            await conn.execute(_INSERT_FACT, _fact(**{column: value}))


# --- reminders ----------------------------------------------------------------


async def test_reminder_dedupe_key_unique(migrated) -> None:
    """Two reminders may not share a ``dedupe_key`` (one reminder per bill)."""
    fact = _fact()
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, fact)
        await conn.execute(_INSERT_REMINDER, _reminder(fact["id"], dedupe_key="k1"))

    with pytest.raises(IntegrityError, match="uq_reminders_dedupe_key"):
        async with migrated.begin() as conn:
            await conn.execute(_INSERT_REMINDER, _reminder(fact["id"], dedupe_key="k1"))


async def test_deleting_fact_cascades_to_reminders(migrated) -> None:
    """``DELETE FROM email_facts`` removes the dependent reminders too."""
    kept, gone = _fact(source_message_id="keep"), _fact(source_message_id="gone")
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, kept)
        await conn.execute(_INSERT_FACT, gone)
        await conn.execute(_INSERT_REMINDER, _reminder(kept["id"]))
        await conn.execute(_INSERT_REMINDER, _reminder(gone["id"]))

    async with migrated.begin() as conn:
        await conn.execute(
            text("DELETE FROM email_facts WHERE id = :id"), {"id": gone["id"]}
        )

    assert await _scalar(migrated, "SELECT count(*) FROM reminders") == 1
    assert await _scalar(migrated, "SELECT fact_id FROM reminders") == kept["id"]


async def test_reminder_requires_existing_fact(migrated) -> None:
    """A reminder cannot point at a fact that does not exist."""
    with pytest.raises(IntegrityError, match="reminders_fact_id_fkey"):
        async with migrated.begin() as conn:
            await conn.execute(_INSERT_REMINDER, _reminder(uuid4()))


async def test_reminder_state_check_constraint(migrated) -> None:
    """``state`` is limited to the six states in the design doc."""
    fact = _fact()
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, fact)

    with pytest.raises(IntegrityError, match="ck_reminders_state"):
        async with migrated.begin() as conn:
            await conn.execute(_INSERT_REMINDER, _reminder(fact["id"], state="later"))

    # Every documented state is accepted.
    for state in (
        "needs_review",
        "scheduled",
        "due",
        "done",
        "dismissed",
        "snoozed",
    ):
        async with migrated.begin() as conn:
            await conn.execute(_INSERT_REMINDER, _reminder(fact["id"], state=state))
    assert await _scalar(migrated, "SELECT count(*) FROM reminders") == 6


async def test_reminder_defaults(migrated) -> None:
    """``overdue`` defaults false; ``created_at``/``updated_at`` are set."""
    fact = _fact()
    async with migrated.begin() as conn:
        await conn.execute(_INSERT_FACT, fact)
        await conn.execute(_INSERT_REMINDER, _reminder(fact["id"]))
    async with migrated.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT overdue, snooze_until, created_at IS NOT NULL, "
                    "updated_at IS NOT NULL FROM reminders"
                )
            )
        ).one()
    assert tuple(row) == (False, None, True, True)


# --- gmail_sync_state ---------------------------------------------------------


async def test_gmail_sync_state_is_a_singleton_row(migrated) -> None:
    """Only ``id = 1`` is allowed; the default insert needs no columns."""
    async with migrated.begin() as conn:
        await conn.execute(text("INSERT INTO gmail_sync_state DEFAULT VALUES"))
    async with migrated.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT id, status, history_id FROM gmail_sync_state")
            )
        ).one()
    assert tuple(row) == (1, "idle", None)

    with pytest.raises(IntegrityError, match="ck_gmail_sync_state_singleton"):
        async with migrated.begin() as conn:
            await conn.execute(
                text("INSERT INTO gmail_sync_state (id, status) VALUES (2, 'idle')")
            )


async def test_gmail_sync_state_status_check_constraint(migrated) -> None:
    """``status`` is idle|syncing|error."""
    with pytest.raises(IntegrityError, match="ck_gmail_sync_state_status"):
        async with migrated.begin() as conn:
            await conn.execute(
                text("INSERT INTO gmail_sync_state (status) VALUES ('paused')")
            )


# --- ORM models ---------------------------------------------------------------


async def test_orm_models_round_trip(migrated) -> None:
    """The ORM models insert with Python-side defaults and read back typed."""
    from decimal import Decimal

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models import EmailFactRecord, GmailSyncStateRecord, ReminderRecord

    session_factory = async_sessionmaker(migrated, expire_on_commit=False)
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    fact = EmailFactRecord(
        source_message_id="m",
        source_thread_id="t",
        sender="s@example.com",
        subject="Bill",
        received_at=now,
        kind="bill",
        payee="Example Energy",
        amount=Decimal("42.00"),
        currency="AUD",
        due_date=date(2026, 12, 15),
        evidence="Amount due $42.00",
        confidence="high",
        model_confidence=0.9,
        extractor_version="v1",
    )
    reminder = ReminderRecord(
        fact=fact,
        dedupe_key="abc",
        title="Pay Example Energy",
        due_date=date(2026, 12, 15),
        remind_at=now,
        state="scheduled",
    )
    async with session_factory() as session:
        session.add_all([GmailSyncStateRecord(), fact, reminder])
        await session.commit()

    async with session_factory() as session:
        loaded = await session.get(ReminderRecord, reminder.id)
        state = await session.get(GmailSyncStateRecord, 1)

    assert loaded is not None and state is not None
    assert loaded.fact_id == fact.id
    assert loaded.overdue is False
    assert loaded.remind_at.tzinfo is not None
    assert fact.source == "gmail"
    assert fact.amount == Decimal("42.00")
    assert state.status == "idle"
