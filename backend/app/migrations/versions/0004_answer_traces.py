"""Answer traces: one row per question, why the answer came out as it did (#184).

Revision ID: 0004_answer_traces
Revises: 0003_user_ownership_stamps
Create Date: 2026-12-04

Creates ``answer_traces`` (see ``app/models/answer_trace.py``). Passages are
stored as references (path, chunk index, score, rank, cited), never text.
Both links, to the conversation and to the assistant message, are nullable
and ``ON DELETE CASCADE``, so deleting a chat deletes its traces.
``created_at`` is indexed for the retention prune and the newest-first
admin list; ``conversation_id`` for ``GET /admin/traces?conversation_id=``.

Purely additive: a new table, nothing existing is touched. The downgrade
drops the table and loses only the traces.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_answer_traces"
down_revision: Union[str, Sequence[str], None] = "0003_user_ownership_stamps"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns() -> list[sa.Column]:
    """Every column of ``answer_traces``, in model order."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    return [
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("message_id", sa.UUID(), nullable=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("top_k", sa.Integer(), nullable=False),
        sa.Column("streamed", sa.Boolean(), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("answer_tier", sa.String(length=16), nullable=True),
        sa.Column("refused", sa.Boolean(), nullable=False),
        sa.Column("wiki_refused", sa.Boolean(), nullable=False),
        sa.Column("error", sa.String(length=120), nullable=True),
        sa.Column("tiers", jsonb, nullable=False),
        sa.Column("passages", jsonb, nullable=False),
        sa.Column("config", jsonb, nullable=False),
        sa.Column("hyde_ms", sa.Float(), nullable=True),
        sa.Column("embed_ms", sa.Float(), nullable=False),
        sa.Column("retrieve_ms", sa.Float(), nullable=False),
        sa.Column("generate_ms", sa.Float(), nullable=False),
        sa.Column("first_token_ms", sa.Float(), nullable=True),
        sa.Column("total_ms", sa.Float(), nullable=False),
    ]


def upgrade() -> None:
    """Create ``answer_traces`` with its cascading links and two indexes."""
    op.create_table(
        "answer_traces",
        *_columns(),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name="answer_traces_conversation_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name="answer_traces_message_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="answer_traces_pkey"),
    )
    op.create_index("ix_answer_traces_created_at", "answer_traces", ["created_at"])
    op.create_index(
        "ix_answer_traces_conversation_id", "answer_traces", ["conversation_id"]
    )


def downgrade() -> None:
    """Drop the table; its indexes and constraints go with it."""
    op.drop_table("answer_traces")
