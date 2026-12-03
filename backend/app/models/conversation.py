"""ORM models for persisted conversations and their messages.

Phase 2 requirement: chats must survive a page refresh. A conversation
is a titled container ordered by last activity; messages hang off it
with a role, the text, and (for assistant turns) the citation sources
that accompanied the answer.

Design notes:

* ``sources`` is stored as JSONB rather than a normalized table. The
  frontend only ever round-trips the citation list as an opaque payload
  for redisplay — nothing filters or joins on individual citations — so
  a relational breakout would add tables without adding queries.
* ``updated_at`` on the conversation is bumped on every message insert;
  the sidebar lists conversations by that column, newest first.
* Messages cascade-delete with their conversation (``ondelete=CASCADE``
  plus ORM-level ``delete-orphan``) so removal is one statement.
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def _utcnow() -> datetime:
    """Timezone-aware now; column default kept in Python for testability."""
    return datetime.now(timezone.utc)


class ConversationRecord(Base):
    """One chat thread, ordered in the sidebar by ``updated_at``."""

    __tablename__ = "conversations"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    # Sidebar label. Defaults to "New chat" and is replaced by the first
    # user message (truncated) so untitled chats stay identifiable.
    title: Mapped[str] = mapped_column(
        String(120), nullable=False, default="New chat"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    # Last-activity timestamp; bumped on every message insert. Indexed
    # because the list endpoint orders by it on every sidebar refresh.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True
    )

    messages: Mapped[list["MessageRecord"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="MessageRecord.created_at",
    )


class MessageRecord(Base):
    """One user or assistant turn inside a conversation."""

    __tablename__ = "messages"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    conversation_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # "user" or "assistant". Validated at the API edge (Pydantic Literal);
    # the column stays a plain string so history survives schema tweaks.
    role: Mapped[str] = mapped_column(String(16), nullable=False)

    content: Mapped[str] = mapped_column(Text, nullable=False)

    # Citation payload for assistant turns (list of QuerySource dicts).
    # Opaque JSONB by design — see module docstring.
    sources: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    conversation: Mapped[ConversationRecord] = relationship(
        back_populates="messages"
    )
