"""Contextual retrieval: a nullable situating line per chunk (#169).

Revision ID: 0005_chunk_context
Revises: 0004_answer_traces
Create Date: 2026-12-04

Adds ``chunks.context`` (nullable ``TEXT``): one sentence the chat model
writes at ingest, when ``CONTEXTUAL_RETRIEVAL_ENABLED`` is on, to situate the
chunk in its document. It is retrieval input only, so the full-text GIN index
is rebuilt on ``coalesce(context, '') || ' ' || content``; a row without a
line searches exactly as before. Existing rows keep their text and get NULL.

Raw ``IF [NOT] EXISTS`` SQL, as in ``0001_baseline``: a pre-Alembic
database is built from the current models, so it may already have the column
and the new index when this revision first runs over it.

The downgrade restores the content-only index and drops the column, losing
only the lines (the next ingest with the flag on writes them again).
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_chunk_context"
down_revision: Union[str, Sequence[str], None] = "0004_answer_traces"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX = "ix_chunks_content_fts"
# Same expression as app.models.chunk.SEARCH_TSVECTOR_SQL (copied, not
# imported: a revision must not change when the model does).
_WITH_CONTEXT = "to_tsvector('english', (coalesce(context, '') || ' ') || content)"
_CONTENT_ONLY = "to_tsvector('english', content)"


def _rebuild_index(expression: str) -> None:
    """Replace the full-text GIN index with one on ``expression``."""
    op.execute(f"DROP INDEX IF EXISTS {_INDEX}")
    op.execute(f"CREATE INDEX {_INDEX} ON chunks USING gin ({expression})")


def upgrade() -> None:
    """Add the column, then index it together with the content."""
    op.execute("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS context TEXT")
    _rebuild_index(_WITH_CONTEXT)


def downgrade() -> None:
    """Index content alone again, then drop the column."""
    _rebuild_index(_CONTENT_ONLY)
    op.execute("ALTER TABLE chunks DROP COLUMN IF EXISTS context")
