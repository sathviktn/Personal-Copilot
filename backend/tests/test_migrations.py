"""Integration tests for the Alembic migration stack (#29, ADR-008).

Each test runs against its own throwaway database (``<test_db>_mig_<n>``)
so it can start from a precise schema shape — empty, a Phase-1 dev DB, or a
DB built by the pre-Alembic ``init_db`` — without disturbing the shared
``copilot_test`` database every other test uses.

What is proven here:

* The baseline migration produces exactly the schema the ORM models
  declare (``compare_metadata`` finds no drift), so models and migrations
  cannot silently diverge.
* A dev database created by the old ``create_all`` + ``ALTER`` bootstrap,
  or an even older Phase-1 one, upgrades in place with its rows intact.
* Re-running the upgrade is a no-op, and ``alembic_version`` ends at head.
"""

import itertools
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import TEST_DATABASE_URL, _maintenance_database_dsn

_counter = itertools.count()

# The v0.5 schema the baseline revision adopts; see 0001_baseline.py.
_PRE_ALEMBIC_TABLES = ("chunks", "conversations", "messages", "sources")

# A real 768-dim vector literal for pgvector inserts.
_VEC = "[" + ",".join(["0.1"] * 768) + "]"


def _admin(sql: str) -> None:
    """Run one autocommit statement against the maintenance database."""
    import psycopg2

    conn = psycopg2.connect(_maintenance_database_dsn(TEST_DATABASE_URL))
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


@pytest.fixture
async def scratch_engine(require_db) -> AsyncIterator[AsyncEngine]:
    """Yield an async engine bound to a brand-new, empty database."""
    from app.core.database import _to_async_dsn

    base = urlparse(TEST_DATABASE_URL)
    name = f"{base.path.lstrip('/')}_mig_{next(_counter)}"
    _admin(f'DROP DATABASE IF EXISTS "{name}"')
    _admin(f'CREATE DATABASE "{name}"')
    dsn = base._replace(path=f"/{name}").geturl()
    eng = create_async_engine(_to_async_dsn(dsn), poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()
        _admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


async def _scalar(eng: AsyncEngine, sql: str):
    """Return the first column of the first row of ``sql``."""
    async with eng.connect() as conn:
        return (await conn.execute(text(sql))).scalar()


async def _columns(eng: AsyncEngine, table: str) -> set[str]:
    """Return the column names of ``table``."""
    async with eng.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = :t"
            ),
            {"t": table},
        )
        return {r[0] for r in rows}


def _head_revision() -> str:
    """Return the head revision id of the app's migration scripts."""
    from alembic.script import ScriptDirectory

    from app.core.database import alembic_config

    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert head is not None
    return head


async def _schema_drift(eng: AsyncEngine) -> list:
    """Diff the live schema against the ORM metadata (empty list = match)."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app import models  # noqa: F401  (register models on Base)
    from app.core.database import Base

    def _diff(sync_conn):
        ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True})
        return compare_metadata(ctx, Base.metadata)

    async with eng.connect() as conn:
        return await conn.run_sync(_diff)


async def test_fresh_database_upgrades_to_model_schema(scratch_engine) -> None:
    """An empty DB upgraded to head matches the ORM models exactly."""
    from app.core.database import run_migrations

    await run_migrations(scratch_engine)

    assert await _schema_drift(scratch_engine) == []
    assert (
        await _scalar(scratch_engine, "SELECT version_num FROM alembic_version")
        == _head_revision()
    )
    # The FTS GIN index is an expression index; check it by name too.
    assert (
        await _scalar(
            scratch_engine,
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_chunks_content_fts'",
        )
        is not None
    )


async def test_upgrade_is_idempotent(scratch_engine) -> None:
    """Running the upgrade twice leaves one version row and no errors."""
    from app.core.database import run_migrations

    await run_migrations(scratch_engine)
    await run_migrations(scratch_engine)

    assert await _scalar(scratch_engine, "SELECT count(*) FROM alembic_version") == 1


async def test_pre_alembic_dev_database_upgrades_without_data_loss(
    scratch_engine,
) -> None:
    """A DB built by the old create_all+ALTER bootstrap is adopted in place."""
    from app import models  # noqa: F401
    from app.core.database import Base, run_migrations

    # Reproduce the pre-#29 init_db: extension + create_all + FTS index,
    # with no alembic_version table, then put user data in it.
    async with scratch_engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # Only the tables that existed before Alembic (#29): later
        # revisions (e.g. 0002_proactive_tables) must find them absent,
        # exactly as on a real pre-#29 developer database.
        v05_tables = [Base.metadata.tables[t] for t in _PRE_ALEMBIC_TABLES]
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(sync_conn, tables=v05_tables)
        )
        await conn.execute(
            text(
                "INSERT INTO chunks (id, file_path, page_number, chunk_index, "
                "source_type, namespace, file_hash, indexed_at, content, "
                "embedding) VALUES (gen_random_uuid(), 'notes/a.md', 1, 0, "
                f"'local', 'raw', 'h', now(), 'keep me', '{_VEC}')"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES (gen_random_uuid(), 'old chat', now(), now())"
            )
        )

    await run_migrations(scratch_engine)

    assert await _scalar(scratch_engine, "SELECT content FROM chunks") == "keep me"
    assert await _scalar(scratch_engine, "SELECT title FROM conversations") == (
        "old chat"
    )
    assert (
        await _scalar(scratch_engine, "SELECT version_num FROM alembic_version")
        == _head_revision()
    )
    assert await _schema_drift(scratch_engine) == []


async def test_phase1_database_gains_new_columns_and_tables(scratch_engine) -> None:
    """A Phase-1 DB (chunks only, no namespace/file_hash/source_id) upgrades."""
    from app.core.database import run_migrations

    async with scratch_engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(
            text(
                "CREATE TABLE chunks (id UUID PRIMARY KEY, "
                "file_path VARCHAR(1024) NOT NULL, page_number INTEGER NOT NULL, "
                "chunk_index INTEGER NOT NULL, source_type VARCHAR(32) NOT NULL, "
                "indexed_at TIMESTAMPTZ NOT NULL, content TEXT NOT NULL, "
                "embedding vector(768) NOT NULL)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO chunks VALUES (gen_random_uuid(), 'p1.md', 1, 0, "
                f"'local', now(), 'phase one', '{_VEC}')"
            )
        )

    await run_migrations(scratch_engine)

    assert {"namespace", "file_hash", "source_id"} <= await _columns(
        scratch_engine, "chunks"
    )
    # Legacy rows get the same backfill the old ALTERs gave them.
    assert await _scalar(scratch_engine, "SELECT namespace FROM chunks") == "raw"
    assert await _scalar(scratch_engine, "SELECT content FROM chunks") == "phase one"
    for table in ("conversations", "messages", "sources"):
        assert await _columns(scratch_engine, table), table


_OWNERSHIP_COLUMNS = {"user_confirmed_at", "user_edited_at"}


async def _alembic(eng: AsyncEngine, direction: str, revision: str) -> None:
    """Run ``alembic upgrade|downgrade <revision>`` on ``eng``."""
    from alembic import command

    from app.core.database import alembic_config

    def _run(sync_conn) -> None:
        cfg = alembic_config()
        cfg.attributes["connection"] = sync_conn
        getattr(command, direction)(cfg, revision)

    async with eng.begin() as conn:
        await conn.run_sync(_run)


async def test_ownership_stamps_revision_keeps_rows_and_is_reversible(
    scratch_engine,
) -> None:
    """0003 (#145) adds nullable stamps to live tables without touching rows."""
    await _alembic(scratch_engine, "upgrade", "0002_proactive_tables")
    async with scratch_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO email_facts (id, source_message_id, source_thread_id, "
                "sender, subject, received_at, kind, evidence, confidence, "
                "extractor_version) VALUES (gen_random_uuid(), 'm1', 't1', 's', "
                "'subj', now(), 'bill', 'quote', 'high', 'v')"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO reminders (id, fact_id, dedupe_key, title, due_date, "
                "remind_at, state) SELECT gen_random_uuid(), id, 'k', 'title', "
                "current_date, now(), 'scheduled' FROM email_facts"
            )
        )
    assert not _OWNERSHIP_COLUMNS & await _columns(scratch_engine, "reminders")

    await _alembic(scratch_engine, "upgrade", "head")

    for table in ("email_facts", "reminders"):
        assert _OWNERSHIP_COLUMNS <= await _columns(scratch_engine, table), table
        assert (
            await _scalar(
                scratch_engine,
                f"SELECT count(*) FROM {table} WHERE user_confirmed_at IS NULL "  # noqa: S608
                "AND user_edited_at IS NULL",
            )
            == 1
        ), table
    assert await _schema_drift(scratch_engine) == []

    await _alembic(scratch_engine, "downgrade", "0002_proactive_tables")

    for table in ("email_facts", "reminders"):
        assert not _OWNERSHIP_COLUMNS & await _columns(scratch_engine, table), table
        assert await _scalar(scratch_engine, f"SELECT count(*) FROM {table}") == 1  # noqa: S608


async def test_answer_traces_revision_cascades_and_is_reversible(
    scratch_engine,
) -> None:
    """0004 (#184) adds ``answer_traces``; a chat's traces go with the chat."""
    await _alembic(scratch_engine, "upgrade", "0003_user_ownership_stamps")
    assert not await _columns(scratch_engine, "answer_traces")

    await _alembic(scratch_engine, "upgrade", "head")
    assert await _schema_drift(scratch_engine) == []
    async with scratch_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES ('00000000-0000-4000-8000-000000000001', 'c', now(), now())"
            )
        )
        for conversation in ("'00000000-0000-4000-8000-000000000001'", "NULL"):
            await conn.execute(
                text(
                    "INSERT INTO answer_traces (id, created_at, conversation_id, "
                    "question, mode, top_k, streamed, outcome, refused, "
                    "wiki_refused, tiers, passages, config, embed_ms, retrieve_ms, "
                    "generate_ms, total_ms) VALUES (gen_random_uuid(), now(), "
                    f"{conversation}, 'q', 'fast', 5, false, 'refused', true, "  # noqa: S608
                    "false, '[]', '[]', '{}', 0, 0, 0, 0)"
                )
            )
        await conn.execute(text("DELETE FROM conversations"))
    assert await _scalar(scratch_engine, "SELECT count(*) FROM answer_traces") == 1

    await _alembic(scratch_engine, "downgrade", "0003_user_ownership_stamps")
    assert not await _columns(scratch_engine, "answer_traces")


async def _index_definition(eng: AsyncEngine, name: str) -> str:
    """Return ``pg_indexes.indexdef`` lowercased (Postgres prints COALESCE)."""
    sql = f"SELECT indexdef FROM pg_indexes WHERE indexname = '{name}'"  # noqa: S608
    return str(await _scalar(eng, sql) or "").lower()


async def test_chunk_context_revision_keeps_rows_and_is_reversible(
    scratch_engine,
) -> None:
    """0005 (#169) adds nullable ``chunks.context`` and searches it with content."""
    await _alembic(scratch_engine, "upgrade", "0004_answer_traces")
    async with scratch_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO chunks (id, file_path, page_number, chunk_index, "
                "source_type, namespace, file_hash, indexed_at, content, embedding) "
                "VALUES (gen_random_uuid(), 'a.md', 1, 0, 'local', 'raw', '', now(), "
                "'kept text', array_fill(0.01, ARRAY[768])::vector)"
            )
        )

    await _alembic(scratch_engine, "upgrade", "head")
    assert await _schema_drift(scratch_engine) == []
    assert "context" in await _columns(scratch_engine, "chunks")
    assert await _scalar(scratch_engine, "SELECT content FROM chunks") == "kept text"
    assert await _scalar(scratch_engine, "SELECT context FROM chunks") is None
    assert "coalesce(context" in await _index_definition(
        scratch_engine, "ix_chunks_content_fts"
    )

    await _alembic(scratch_engine, "downgrade", "0004_answer_traces")
    assert "context" not in await _columns(scratch_engine, "chunks")
    assert await _scalar(scratch_engine, "SELECT count(*) FROM chunks") == 1
    assert "coalesce" not in await _index_definition(
        scratch_engine, "ix_chunks_content_fts"
    )
