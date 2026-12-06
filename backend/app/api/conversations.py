"""Conversation persistence endpoints.

Chats survive a page refresh: the frontend creates a conversation
lazily on the first message, appends each user/assistant turn, and
reloads the sidebar list + message history on startup. Deliberately
plain CRUD over Postgres — no LLM-managed memory (see docs/research.md,
MemGPT entry, for why that's an anti-goal on a local 14B model).

Saving an assistant turn with its answer's ``trace_id`` links that answer
trace to the message (#184); see :mod:`app.services.trace_store`.
"""

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import func, select

from app.core.database import AsyncSessionLocal
from app.models.conversation import ConversationRecord, MessageRecord, _utcnow
from app.models.schemas import (
    ConversationCreateRequest,
    ConversationDetail,
    ConversationListResponse,
    ConversationSummary,
    MessageCreateRequest,
    MessageOut,
)
from app.services import trace_store

logger = logging.getLogger(__name__)

router = APIRouter()

# Sidebar titles come from the first user message; keep them short.
AUTO_TITLE_MAX_CHARS = 60
DEFAULT_TITLE = "New chat"


def _parse_conversation_id(conversation_id: str) -> UUID:
    """Convert the path parameter, mapping malformed ids to 404 (not 500)."""
    try:
        return UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc


async def _get_conversation_or_404(session, conversation_uuid: UUID):
    """Load one conversation row or raise a 404."""
    conversation = await session.get(ConversationRecord, conversation_uuid)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.post("/conversations", response_model=ConversationSummary, status_code=201)
async def create_conversation(
    req: ConversationCreateRequest,
) -> ConversationSummary:
    """Create a new (possibly untitled) conversation."""
    async with AsyncSessionLocal() as session:
        conversation = ConversationRecord(
            title=(req.title or "").strip() or DEFAULT_TITLE
        )
        session.add(conversation)
        await session.commit()
        await session.refresh(conversation)
        return ConversationSummary(
            id=str(conversation.id),
            title=conversation.title,
            updated_at=conversation.updated_at.isoformat(),
            message_count=0,
        )


@router.get("/conversations", response_model=ConversationListResponse)
async def list_conversations() -> ConversationListResponse:
    """List conversations for the sidebar, most recently active first."""
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(
                    ConversationRecord,
                    func.count(MessageRecord.id).label("message_count"),
                )
                .outerjoin(MessageRecord)
                .group_by(ConversationRecord.id)
                .order_by(ConversationRecord.updated_at.desc())
            )
        ).all()
    return ConversationListResponse(
        conversations=[
            ConversationSummary(
                id=str(conversation.id),
                title=conversation.title,
                updated_at=conversation.updated_at.isoformat(),
                message_count=message_count,
            )
            for conversation, message_count in rows
        ]
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(conversation_id: str) -> ConversationDetail:
    """Return one conversation with its full ordered message history."""
    conversation_uuid = _parse_conversation_id(conversation_id)
    async with AsyncSessionLocal() as session:
        conversation = await _get_conversation_or_404(session, conversation_uuid)
        messages = (
            (
                await session.execute(
                    select(MessageRecord)
                    .where(MessageRecord.conversation_id == conversation_uuid)
                    .order_by(MessageRecord.created_at, MessageRecord.id)
                )
            )
            .scalars()
            .all()
        )
        return ConversationDetail(
            id=str(conversation.id),
            title=conversation.title,
            created_at=conversation.created_at.isoformat(),
            messages=[
                MessageOut(
                    id=str(message.id),
                    role=message.role,
                    content=message.content,
                    sources=message.sources or [],
                    created_at=message.created_at.isoformat(),
                )
                for message in messages
            ],
        )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageOut,
    status_code=201,
)
async def append_message(conversation_id: str, req: MessageCreateRequest) -> MessageOut:
    """Append one turn, bump last-activity, and auto-title untitled chats.

    An assistant turn sent with its answer's ``trace_id`` also links that
    trace (#184) to the new message, so deleting the chat deletes the trace.
    """
    conversation_uuid = _parse_conversation_id(conversation_id)
    link = req.trace_id if req.role == "assistant" else None
    if link is not None:
        # The trace INSERT runs in the background; give it a moment to land.
        await trace_store.trace_writer.wait_for(link)
    async with AsyncSessionLocal() as session:
        conversation = await _get_conversation_or_404(session, conversation_uuid)
        message = MessageRecord(
            conversation_id=conversation_uuid,
            role=req.role,
            content=req.content,
            sources=[source.model_dump() for source in req.sources] or None,
        )
        session.add(message)
        # The first user message names an untitled chat; truncation keeps
        # the sidebar readable.
        if req.role == "user" and conversation.title == DEFAULT_TITLE:
            conversation.title = req.content.strip()[:AUTO_TITLE_MAX_CHARS]
        conversation.updated_at = _utcnow()
        if link is not None:
            await session.flush()  # assigns message.id for the trace link
            await trace_store.link_trace(session, link, conversation_uuid, message.id)
        await session.commit()
        await session.refresh(message)
        return MessageOut(
            id=str(message.id),
            role=message.role,
            content=message.content,
            sources=message.sources or [],
            created_at=message.created_at.isoformat(),
        )


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str) -> Response:
    """Delete a conversation; messages cascade with it."""
    conversation_uuid = _parse_conversation_id(conversation_id)
    async with AsyncSessionLocal() as session:
        conversation = await _get_conversation_or_404(session, conversation_uuid)
        await session.delete(conversation)
        await session.commit()
    return Response(status_code=204)
