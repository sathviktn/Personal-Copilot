"""Database work behind the system/admin API (#161).

Everything here is deliberately boring SQL, kept apart from
:mod:`app.api.admin` so the route module only decides *who may call* and
this module only decides *what a call does*. That split also lets the
destructive functions be tested against a real Postgres without HTTP.

Load-bearing decisions:

* **Count, then delete, in one transaction.** Each ``clear_*`` function
  returns how many rows it removed. Cascaded rows (messages with their
  conversation, reminders with their fact) cannot be counted after the
  parent is gone, so they are counted first; doing both inside
  ``session.begin()`` means the numbers describe exactly what was deleted
  and a failure removes nothing.
* **Data only, never schema.** Unlike ``make reset-db`` (which drops every
  table and re-runs the migrations), nothing here touches the schema or
  ``alembic_version``. That is why the app keeps working straight after a
  reset, with no restart.
* **No vectors leave the database.** ``list_chunks`` selects named columns,
  not the ORM entity, so 768 floats per chunk are never loaded or sent.
* **OAuth token files are out of scope.** They are files, not rows, and
  deleting one disconnects an account; ``DELETE /gmail`` owns that.
"""

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.models.chunk import ChunkRecord
from app.models.conversation import ConversationRecord, MessageRecord
from app.models.email_fact import EmailFactRecord
from app.models.gmail_sync_state import GmailSyncStateRecord
from app.models.reminder import ReminderRecord
from app.models.source import SourceRecord

#: The chunk namespaces the app writes; always reported, even when empty.
NAMESPACES: tuple[str, ...] = ("raw", "wiki")

SessionFactory = async_sessionmaker[AsyncSession]


async def _count(session: AsyncSession, model: Any) -> int:
    """Number of rows in ``model``'s table."""
    result = await session.execute(select(func.count()).select_from(model))
    return int(result.scalar_one())


async def _per_namespace(session: AsyncSession, column: Any) -> dict[str, int]:
    """``count(column)`` grouped by chunk namespace, zero-filled."""
    rows = await session.execute(
        select(ChunkRecord.namespace, func.count(column)).group_by(
            ChunkRecord.namespace
        )
    )
    counts = {namespace: 0 for namespace in NAMESPACES}
    counts.update({namespace: int(total) for namespace, total in rows.all()})
    return counts


async def collect_stats(
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, Any]:
    """Row counts for everything the app stores; the body of ``/admin/stats``."""
    async with session_factory() as session:
        return {
            "conversations": await _count(session, ConversationRecord),
            "messages": await _count(session, MessageRecord),
            "sources": await _count(session, SourceRecord),
            "chunks": await _per_namespace(session, ChunkRecord.id),
            "files": await _per_namespace(session, ChunkRecord.file_path.distinct()),
            "email_facts": await _count(session, EmailFactRecord),
            "reminders": await _count(session, ReminderRecord),
        }


async def list_files(
    namespace: str | None = None,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> list[dict[str, Any]]:
    """Indexed files with their chunk counts, ordered by namespace then path."""
    stmt = (
        select(ChunkRecord.namespace, ChunkRecord.file_path, func.count())
        .group_by(ChunkRecord.namespace, ChunkRecord.file_path)
        .order_by(ChunkRecord.namespace, ChunkRecord.file_path)
    )
    if namespace is not None:
        stmt = stmt.where(ChunkRecord.namespace == namespace)
    async with session_factory() as session:
        rows = (await session.execute(stmt)).all()
    return [
        {"file_path": path, "namespace": space, "chunks": int(total)}
        for space, path, total in rows
    ]


async def list_chunks(
    file_path: str | None,
    namespace: str | None,
    limit: int,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> list[dict[str, Any]]:
    """Chunk text and metadata (never the embedding), in reading order."""
    stmt = select(
        ChunkRecord.file_path,
        ChunkRecord.namespace,
        ChunkRecord.page_number,
        ChunkRecord.chunk_index,
        ChunkRecord.source_type,
        ChunkRecord.indexed_at,
        ChunkRecord.content,
    ).order_by(
        ChunkRecord.namespace,
        ChunkRecord.file_path,
        ChunkRecord.page_number,
        ChunkRecord.chunk_index,
    )
    if file_path is not None:
        stmt = stmt.where(ChunkRecord.file_path == file_path)
    if namespace is not None:
        stmt = stmt.where(ChunkRecord.namespace == namespace)
    async with session_factory() as session:
        rows = (await session.execute(stmt.limit(limit))).mappings().all()
    return [dict(row) for row in rows]


async def _clear_conversations(session: AsyncSession) -> dict[str, int]:
    """Delete every conversation; messages go with them by FK cascade."""
    removed = {
        "conversations": await _count(session, ConversationRecord),
        "messages": await _count(session, MessageRecord),
    }
    await session.execute(delete(ConversationRecord))
    return removed


async def _clear_index(session: AsyncSession, namespace: str) -> dict[str, int]:
    """Delete chunks in one namespace, or all chunks plus the sources."""
    removed = {"chunks": 0, "sources": 0}
    stmt = delete(ChunkRecord)
    if namespace != "all":
        stmt = stmt.where(ChunkRecord.namespace == namespace)
    else:
        removed["sources"] = await _count(session, SourceRecord)
    counts = await _per_namespace(session, ChunkRecord.id)
    removed["chunks"] = (
        sum(counts.values()) if namespace == "all" else counts.get(namespace, 0)
    )
    # Chunks first: they reference ``sources`` and that FK does not cascade.
    await session.execute(stmt)
    if namespace == "all":
        await session.execute(delete(SourceRecord))
    return removed


async def _clear_reminders(session: AsyncSession) -> dict[str, int]:
    """Delete every email fact (reminders cascade) and the Gmail sync cursor.

    The cursor goes too so the next sync re-reads the lookback window and
    can rebuild the facts; keeping it would make them unrecoverable until
    new mail arrived.
    """
    removed = {
        "email_facts": await _count(session, EmailFactRecord),
        "reminders": await _count(session, ReminderRecord),
    }
    await session.execute(delete(EmailFactRecord))
    await session.execute(delete(GmailSyncStateRecord))
    return removed


async def clear_conversations(
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, int]:
    """Clear all chat history; returns ``{conversations, messages}`` removed."""
    async with session_factory() as session, session.begin():
        return await _clear_conversations(session)


async def clear_index(
    namespace: str,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, int]:
    """Clear indexed chunks for ``raw``, ``wiki`` or ``all`` (also sources)."""
    async with session_factory() as session, session.begin():
        return await _clear_index(session, namespace)


async def clear_reminders(
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, int]:
    """Clear bill facts and reminders; returns the counts removed."""
    async with session_factory() as session, session.begin():
        return await _clear_reminders(session)


async def clear_everything(
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, int]:
    """Clear every data table in one transaction; all or nothing."""
    async with session_factory() as session, session.begin():
        removed = await _clear_conversations(session)
        removed.update(await _clear_index(session, "all"))
        removed.update(await _clear_reminders(session))
    return removed
