"""Baseline: the schema as of v0.5 (chunks, conversations, messages, sources).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-03

Why raw ``IF NOT EXISTS`` SQL instead of ``op.create_table``: this
revision has to *adopt* databases that already exist. Before #29 the app
bootstrapped its schema with ``Base.metadata.create_all`` plus idempotent
``ALTER TABLE ... ADD COLUMN IF NOT EXISTS`` statements, so a developer's
DB can be in any of several shapes (Phase-1 chunks table only; full v0.5
schema; anything in between) and has no ``alembic_version`` row. Making
every statement idempotent lets one code path handle an empty DB and every
legacy shape, with no data touched — the legacy ``ALTER``s are carried over
verbatim, including the server defaults that backfill old rows.

Every revision AFTER this one is an ordinary, non-idempotent migration.
``tests/test_migrations.py`` checks this revision against the ORM models
(``compare_metadata``), so the two cannot drift.
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_baseline"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UPGRADE = [
    # pgvector must exist before any vector(768) column.
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE IF NOT EXISTS chunks (
        id UUID NOT NULL,
        file_path VARCHAR(1024) NOT NULL,
        page_number INTEGER NOT NULL,
        chunk_index INTEGER NOT NULL,
        source_type VARCHAR(32) NOT NULL,
        namespace VARCHAR(32) NOT NULL,
        file_hash VARCHAR(64) NOT NULL,
        source_id UUID,
        indexed_at TIMESTAMP WITH TIME ZONE NOT NULL,
        content TEXT NOT NULL,
        embedding vector(768) NOT NULL,
        CONSTRAINT chunks_pkey PRIMARY KEY (id)
    )
    """,
    # Legacy adoption: Phase-1 DBs predate these columns. No-ops on a
    # table created above. Defaults backfill existing rows (same as the
    # pre-#29 init_db did).
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS namespace VARCHAR(32) "
    "NOT NULL DEFAULT 'raw'",
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS file_hash VARCHAR(64) "
    "NOT NULL DEFAULT ''",
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS source_id UUID",
    "CREATE INDEX IF NOT EXISTS ix_chunks_file_path ON chunks (file_path)",
    "CREATE INDEX IF NOT EXISTS ix_chunks_source_id ON chunks (source_id)",
    # Hybrid search full-text leg (Phase 3). Expression must match the
    # query side in services/retrieval.py exactly or the planner skips it.
    "CREATE INDEX IF NOT EXISTS ix_chunks_content_fts "
    "ON chunks USING gin (to_tsvector('english', content))",
    """
    CREATE TABLE IF NOT EXISTS conversations (
        id UUID NOT NULL,
        title VARCHAR(120) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT conversations_pkey PRIMARY KEY (id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_conversations_updated_at "
    "ON conversations (updated_at)",
    """
    CREATE TABLE IF NOT EXISTS messages (
        id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        role VARCHAR(16) NOT NULL,
        content TEXT NOT NULL,
        sources JSONB,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT messages_pkey PRIMARY KEY (id),
        CONSTRAINT messages_conversation_id_fkey FOREIGN KEY (conversation_id)
            REFERENCES conversations (id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_messages_conversation_id "
    "ON messages (conversation_id)",
    """
    CREATE TABLE IF NOT EXISTS sources (
        id UUID NOT NULL,
        type VARCHAR(32) NOT NULL,
        label VARCHAR(255) NOT NULL,
        folder_path TEXT,
        folder_id VARCHAR(255),
        status VARCHAR(16) NOT NULL,
        documents INTEGER NOT NULL,
        chunks INTEGER NOT NULL,
        error TEXT,
        last_synced_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT sources_pkey PRIMARY KEY (id)
    )
    """,
]


def upgrade() -> None:
    """Create (or adopt) the v0.5 schema idempotently."""
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    """Drop every app table. The ``vector`` extension is left installed."""
    for table in ("messages", "conversations", "sources", "chunks"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
