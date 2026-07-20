"""ORM model for a durably-connected document source.

A "source" is a named, persistent connection to one document location
(a local folder, a Google Drive folder) — distinct from the older
single-shot `/ingest` endpoint, which has no memory of what was ingested
last time. Sources survive restarts, sync independently in the
background, and own the chunks they produced via `ChunkRecord.source_id`
so deleting a source cleanly removes exactly its data.

Config is explicit typed columns (``folder_path`` / ``folder_id``), not
a JSONB blob — same "typed storage over opaque JSON" call as
``ChunkRecord`` (see ADR-001). ``documents``/``chunks``/``status`` are
last-known-good values, updated only when a sync finishes; *live*
in-progress percentage while syncing is tracked in-memory by
``app.api.sources`` (mirroring the existing ingest-status pattern) and
merged into API responses, not persisted per-tick.
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def _utcnow() -> datetime:
    """Timezone-aware now; column default kept in Python for testability."""
    return datetime.now(timezone.utc)


class SourceRecord(Base):
    """A durably-connected document source."""

    __tablename__ = "sources"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    # "local" or "google_drive". Kept a plain string (not an enum column)
    # so adding a third source type later is a code change, not a migration.
    type: Mapped[str] = mapped_column(String(32), nullable=False)

    # User-facing name shown in the Sources panel.
    label: Mapped[str] = mapped_column(String(255), nullable=False)

    # Exactly one of these is set, matching the source's `type`.
    folder_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    folder_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # "idle" | "syncing" | "done" | "error". Live progress percentage
    # during "syncing" lives in the in-memory StatusStore, not here.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="idle")

    # Last-known counts from the most recently completed (or failed) sync.
    documents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
