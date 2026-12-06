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
* **Conversations are read-only here (#185).** ``list_conversations`` and
  ``get_conversation`` give the owner's admin page every chat with its
  stored citations and linked trace; editing stays with the normal API.
* **Answer traces go with chat history (#184).** Clearing conversations
  clears *every* trace, linked to a chat or not: a trace holds the question
  text, so "clear my chats" must not leave the questions behind.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.models.answer_trace import AnswerTraceRecord
from app.models.chunk import ChunkRecord
from app.models.conversation import ConversationRecord, MessageRecord
from app.models.email_fact import EmailFactRecord
from app.models.gmail_sync_state import GmailSyncStateRecord
from app.models.reminder import ReminderRecord
from app.models.source import SourceRecord

# Shared with the user-facing knowledge view (#183) so both count alike.
from app.services.knowledge_index import count_per_namespace as _per_namespace

SessionFactory = async_sessionmaker[AsyncSession]


async def _count(session: AsyncSession, model: Any) -> int:
    """Number of rows in ``model``'s table."""
    result = await session.execute(select(func.count()).select_from(model))
    return int(result.scalar_one())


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
            "traces": await _count(session, AnswerTraceRecord),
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
    """Delete every conversation and every answer trace.

    Messages go with their conversation by FK cascade; traces are deleted
    outright, since unlinked ones would survive the cascade.
    """
    removed = {
        "conversations": await _count(session, ConversationRecord),
        "messages": await _count(session, MessageRecord),
        "traces": await _count(session, AnswerTraceRecord),
    }
    await session.execute(delete(AnswerTraceRecord))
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


#: Columns of a trace summary row (``GET /admin/traces``).
_TRACE_SUMMARY_COLUMNS = (
    AnswerTraceRecord.id,
    AnswerTraceRecord.created_at,
    AnswerTraceRecord.question,
    AnswerTraceRecord.mode,
    AnswerTraceRecord.streamed,
    AnswerTraceRecord.outcome,
    AnswerTraceRecord.answer_tier,
    AnswerTraceRecord.refused,
    AnswerTraceRecord.wiki_refused,
    AnswerTraceRecord.total_ms,
    AnswerTraceRecord.first_token_ms,
    AnswerTraceRecord.conversation_id,
    AnswerTraceRecord.message_id,
    AnswerTraceRecord.passages,
)


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    """Collapse a summary row's passage list into two counts."""
    passages = row.pop("passages") or []
    row["passages"] = len(passages)
    row["cited"] = sum(1 for passage in passages if passage.get("cited"))
    return row


async def list_traces(
    limit: int,
    conversation_id: UUID | None = None,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> list[dict[str, Any]]:
    """Answer trace summaries, newest first, optionally for one chat (#184)."""
    stmt = (
        select(*_TRACE_SUMMARY_COLUMNS)
        .order_by(AnswerTraceRecord.created_at.desc())
        .limit(limit)
    )
    if conversation_id is not None:
        stmt = stmt.where(AnswerTraceRecord.conversation_id == conversation_id)
    async with session_factory() as session:
        rows = (await session.execute(stmt)).mappings().all()
    return [_summary(dict(row)) for row in rows]


async def get_trace(
    trace_id: UUID,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, Any] | None:
    """One full answer trace as ``AdminTrace`` fields, or ``None`` (#184)."""
    async with session_factory() as session:
        row = await session.get(AnswerTraceRecord, trace_id)
    if row is None:
        return None
    data = {column: getattr(row, column) for column in row.__table__.columns.keys()}
    timing_keys = ("hyde_ms", "embed_ms", "retrieve_ms", "generate_ms")
    data["timings"] = {
        key: data.pop(key) for key in (*timing_keys, "first_token_ms", "total_ms")
    }
    return data


async def list_conversations(
    limit: int,
    offset: int = 0,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> tuple[list[dict[str, Any]], int]:
    """One page of chats, last activity first, and the total count (#185).

    Message count and newest-message time come from one grouped outer join,
    so an empty chat still appears (count 0, no last message).
    """
    stmt = (
        select(
            ConversationRecord.id,
            ConversationRecord.title,
            ConversationRecord.created_at,
            ConversationRecord.updated_at,
            func.count(MessageRecord.id).label("message_count"),
            func.max(MessageRecord.created_at).label("last_message_at"),
        )
        .outerjoin(
            MessageRecord, MessageRecord.conversation_id == ConversationRecord.id
        )
        .group_by(ConversationRecord.id)
        # id breaks ties so pages never overlap or skip a row.
        .order_by(ConversationRecord.updated_at.desc(), ConversationRecord.id)
        .limit(limit)
        .offset(offset)
    )
    async with session_factory() as session:
        rows = (await session.execute(stmt)).mappings().all()
        total = await _count(session, ConversationRecord)
    return [dict(row) for row in rows], total


async def _trace_ids_by_message(
    session: AsyncSession, conversation_id: UUID
) -> dict[UUID, UUID]:
    """Map each of a chat's answer messages to its linked trace."""
    stmt = (
        select(AnswerTraceRecord.message_id, AnswerTraceRecord.id)
        .where(AnswerTraceRecord.conversation_id == conversation_id)
        .where(AnswerTraceRecord.message_id.is_not(None))
        # Oldest first, so a (rare) second link for one message wins.
        .order_by(AnswerTraceRecord.created_at)
    )
    rows = (await session.execute(stmt)).all()
    # ``message_id`` is non-null here (filtered above); mypy cannot see that.
    return {message: trace for message, trace in rows if message is not None}


async def get_conversation(
    conversation_id: UUID,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, Any] | None:
    """One chat with every turn, its citations and trace link, or ``None``."""
    async with session_factory() as session:
        chat = await session.get(ConversationRecord, conversation_id)
        if chat is None:
            return None
        stmt = (
            select(MessageRecord)
            .where(MessageRecord.conversation_id == conversation_id)
            .order_by(MessageRecord.created_at, MessageRecord.id)
        )
        messages = (await session.execute(stmt)).scalars().all()
        traces = await _trace_ids_by_message(session, conversation_id)
    return {
        "id": chat.id,
        "title": chat.title,
        "created_at": chat.created_at,
        "updated_at": chat.updated_at,
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "sources": message.sources or [],
                "created_at": message.created_at,
                "trace_id": traces.get(message.id),
            }
            for message in messages
        ],
    }
