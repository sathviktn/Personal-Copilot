"""ORM model for an embedded document chunk stored in pgvector.

A row in the ``chunks`` table represents one slice of one document — a
``RecursiveCharacterTextSplitter`` slice, typically ~512 tokens of text —
together with its 768-dim embedding vector and the metadata needed to
attribute the chunk back to its source file at query time.

The columns are intentionally typed (not stored in a generic JSONB blob)
because they're queried directly during ingest and retrieval:

* ``file_path`` is the join key for per-file delete-then-reinsert during
  re-ingestion. The btree index on it is what makes
  ``DELETE WHERE file_path = ANY(...)`` cheap.
* ``page_number`` is surfaced in citations on the frontend so the user
  can jump to the exact PDF page.
* ``indexed_at`` supports watcher and re-index diagnostics.
* ``embedding`` is the vector we actually rank by. The ``vector(768)``
  width must match the embedding model's output (see ADR-001 and
  ``settings.embed_model``).
* ``context`` is the contextual-retrieval line (#169), retrieval input only:
  it is embedded and full-text searched with ``content`` but never shown.
"""

from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# The full-text search input: the contextual-retrieval line (#169), when
# there is one, then the chunk. Rows without a line search exactly as before.
# Migration 0005 builds the GIN index on this expression; keep them in step.
# Parenthesised the way SQLAlchemy reflects it, so Alembic's drift check (which
# strips casts, quotes and spaces but not inner parentheses) sees no change.
SEARCH_TSVECTOR_SQL = (
    "to_tsvector('english', (coalesce(context, '') || ' ') || content)"
)


class ChunkRecord(Base):
    """One embedded chunk of one document.

    Idempotent re-ingestion relies on the ``(file_path)`` index: the
    ingestion service deletes the existing rows for a single successful
    file, then inserts that file's freshly chunked rows in one
    transaction. A failed file can be skipped without affecting other
    files in the same folder ingest.
    """

    __tablename__ = "chunks"

    # GIN index for the hybrid-search full-text leg. Declared on the model
    # (not only in a migration) so Alembic autogenerate and the drift test in
    # tests/test_migrations.py see it. The expression is SEARCH_TSVECTOR_SQL,
    # which services/retrieval.py queries verbatim so Postgres can use it.
    __table_args__ = (
        Index(
            "ix_chunks_content_fts",
            text(SEARCH_TSVECTOR_SQL),
            postgresql_using="gin",
        ),
    )

    # Surrogate primary key. UUIDs avoid the "what file/chunk did row 42
    # come from?" ambiguity that integer PKs invite, and let new rows be
    # generated client-side without a round-trip to the DB.
    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    # Path relative to the workspace root (e.g. ``about-me/bio.md``).
    # Indexed for fast per-file deletes during re-ingestion.
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False, index=True)

    # 1-indexed page number. Always 1 for non-paginated formats (Markdown,
    # plain text). PdfLoader emits 0-indexed pages, which the ingestion
    # service converts to 1-indexed for human-friendly citations.
    page_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # 0-indexed chunk number within a single file. Restarts at 0 for each
    # file so a re-ingest that produces fewer chunks doesn't leave gaps.
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)

    # Connector identifier such as ``"local"`` or ``"google_drive"``.
    # Indexed implicitly by being short and selective; if cardinality
    # grows further a btree index will earn its keep.
    source_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="local"
    )

    # Retrieval namespace. ``raw`` chunks come directly from source
    # documents; ``wiki`` chunks come from the Phase 2 LLM Wiki compiler.
    namespace: Mapped[str] = mapped_column(String(32), nullable=False, default="raw")

    # SHA-256 hash of the logical source content. Raw ingest uses this
    # to skip unchanged files; wiki chunks use the hash of the generated
    # wiki page content.
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    # Which SourceRecord produced this chunk, if ingested through the
    # multi-source dashboard. Nullable: rows from the older single-shot
    # `/ingest` endpoint and wiki-namespace rows (synthesized from ALL raw
    # chunks, not owned by one source) have no single source. No DB-level
    # FK constraint: chunks outlive a missing source row harmlessly, and
    # deletion is an explicit application-level statement instead.
    source_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True, index=True
    )

    # When this row was last (re-)written. Timezone-aware so watcher
    # code can compare against ``os.stat().st_mtime`` deterministically.
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    # Raw chunk text. ``Text`` rather than a sized ``String`` because chunk
    # size is a *target*, not a hard ceiling — a paragraph that the
    # splitter declines to break can be larger than ``settings.chunk_size``.
    content: Mapped[str] = mapped_column(Text, nullable=False)

    # Contextual-retrieval line (#169): one sentence situating this chunk in
    # its document, written at ingest by the chat model when
    # CONTEXTUAL_RETRIEVAL_ENABLED is on. NULL for plain chunks, wiki rows and
    # any document whose model call failed. Retrieval input only: citations
    # and the answer model use ``content``.
    context: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 768-dim embedding. Must match the embedding model's output dimension;
    # changing models requires a schema migration AND a corpus re-ingest.
    embedding: Mapped[list[float]] = mapped_column(Vector(768), nullable=False)
