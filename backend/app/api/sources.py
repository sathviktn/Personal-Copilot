"""Multi-source dashboard: durable, independently-synced document sources.

Distinct from the older single-shot ``/ingest`` endpoint (which has no
persisted identity), a "source" here is a named row in the ``sources``
table that survives restarts, syncs in the background, and owns exactly
the chunks it produced via ``ChunkRecord.source_id`` — so refreshing or
deleting one source never touches another's data.

Concurrency/progress split, mirroring ``app/api/ingest.py``'s pattern:
the ``sources`` table row holds the last-known-durable state (status,
counts, last_synced_at); an in-memory ``_source_progress`` dict of
:class:`~app.core.jobs.StatusStore` (keyed by source id string) is the
*live* source of truth for "is a sync running right now" and its
in-progress percentage, exactly like the older ``_ingest_status``
singleton generalized to many sources instead of one.

Deleted files (#175): a successful sync ends by reconciling the source
against the folder listing it just ingested from
(:func:`~app.services.reconcile.reconcile_source_row`): chunks of files no
longer on disk are deleted (local folders only: the Drive connector skips
folders it cannot list, so its sync only recounts), together with their
wiki pages, in the same transaction that stores the source's new counts,
which are read back from the index rather than from this run's file list.
A sync that cannot list the folder fails before that step and deletes
nothing.

Scope note (v1): sources sync on demand (create, or the manual "sync"
endpoint) — there is no automatic per-source file watcher yet. The
existing global watcher (``app/api/watcher.py``) still covers the older
single-folder flow. Automatic per-source watching is a natural follow-up,
not built here to keep this feature's blast radius contained.
"""

import logging
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException
from sqlalchemy import select

from app.api.ingest import require_allowed_source
from app.core.database import AsyncSessionLocal
from app.core.jobs import StatusStore
from app.models.schemas import (
    GoogleDriveSourceConfig,
    LocalSourceConfig,
    SourceCreateRequest,
    SourceListResponse,
    SourceSummary,
)
from app.models.source import SourceRecord, _utcnow
from app.services.ingestion import IngestService, ProgressCallback
from app.services.reconcile import reconcile_source_row

logger = logging.getLogger(__name__)

router = APIRouter()

# Keyed by string source id (matches the JSON id every caller works with).
# Created lazily so a source that has never synced still has a well-defined
# "idle" entry to check concurrency against.
_source_progress: dict[str, StatusStore] = {}


def _progress_store(source_id: str) -> StatusStore:
    """Return (creating if needed) the live progress store for one source."""
    return _source_progress.setdefault(
        source_id,
        StatusStore(
            {
                "state": "idle",
                "progress": 0,
                "documents": 0,
                "documents_done": 0,
                "chunks": 0,
                "error": None,
            }
        ),
    )


def _on_progress_for(source_id: str) -> ProgressCallback:
    """Build the ingestion progress callback for one source's live store."""
    store = _progress_store(source_id)

    def _progress(file_path: str, done: int, total: int) -> None:
        if file_path == "scanned":
            store.update(documents=total, progress=5)
            return
        store.update(documents_done=done, documents=total)
        if total > 0:
            store.update(progress=5 + int((done / total) * 90))

    return _progress


def _source_config(row: SourceRecord) -> LocalSourceConfig | GoogleDriveSourceConfig:
    """Rebuild the typed source config the ingestion service expects."""
    if row.type == "local":
        assert row.folder_path is not None
        return LocalSourceConfig(folder_path=row.folder_path)
    assert row.folder_id is not None
    return GoogleDriveSourceConfig(folder_id=row.folder_id)


def _detail(row: SourceRecord) -> str:
    """Human-readable location string for the dashboard row."""
    if row.type == "local":
        return row.folder_path or ""
    return f"Google Drive folder: {row.folder_id}"


def _summary(row: SourceRecord) -> SourceSummary:
    """Merge the durable DB row with any live in-progress state."""
    live = _source_progress.get(str(row.id))
    running = live is not None and live["state"] == "running"
    snapshot = live.snapshot() if live else {}
    return SourceSummary(
        id=str(row.id),
        type=row.type,
        label=row.label,
        detail=_detail(row),
        status="syncing" if running else row.status,
        progress=snapshot.get("progress", 100 if row.status == "done" else 0)
        if running
        else (100 if row.status == "done" else 0),
        documents=snapshot.get("documents_done", row.documents)
        if running
        else row.documents,
        chunks=snapshot.get("chunks", row.chunks) if running else row.chunks,
        error=row.error,
        last_synced_at=row.last_synced_at.isoformat() if row.last_synced_at else None,
        created_at=row.created_at.isoformat(),
    )


async def _run_source_sync(source_id: str) -> None:
    """Sync one source: ingest its documents and update durable status.

    Scheduled as a FastAPI background task in normal operation; tests
    await it directly for deterministic control (see tests/test_sources.py).
    """
    store = _progress_store(source_id)
    store.reset(state="running")
    async with AsyncSessionLocal() as session:
        row = await session.get(SourceRecord, UUID(source_id))
        if row is None:
            store.update(state="error", error="Source was deleted")
            return
        config = _source_config(row)

    try:
        result = await IngestService().ingest_source(
            config,
            source_type=row.type,
            progress=_on_progress_for(source_id),
            source_id=UUID(source_id),
        )
        sync_error = _sync_error(result)
        await _record_sync_result(source_id, result, sync_error)
        store.update(
            state="error" if sync_error else "done",
            progress=100,
            error=sync_error,
        )
    except Exception as exc:
        logger.exception("source sync failed for %s", source_id)
        await _record_sync_failure(source_id, str(exc))
        store.update(state="error", error=str(exc))


def _sync_error(result: dict) -> str | None:
    """Summarise per-file failures, or ``None`` if every file ingested.

    A per-file failure is caught inside IngestService and reported in
    ``result["files"]`` rather than raised — without this check a source
    where every file failed to embed would still read "done".
    """
    failed = [f for f in result["files"] if f["status"] == "failed"]
    if not failed:
        return None
    return (
        f"{len(failed)} of {len(result['files'])} file(s) failed: {failed[0]['error']}"
    )


async def _record_sync_result(
    source_id: str, result: dict, sync_error: str | None
) -> None:
    """Forget files gone from the source, then persist status and counts.

    One transaction: the deletes and the counts they produce land together,
    so the dashboard never shows numbers the index does not hold (#175).
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            row = await session.get(SourceRecord, UUID(source_id))
            if row is None:
                return
            # Only a strict local listing carries "present" (see ingestion).
            removed = await reconcile_source_row(session, row, result.get("present"))
            row.status = "error" if sync_error else "done"
            row.error = sync_error
            row.last_synced_at = _utcnow()
    if removed:
        logger.info("source %s: forgot %d removed file(s)", source_id, len(removed))


async def _record_sync_failure(source_id: str, error: str) -> None:
    """Mark the source row as errored after an unexpected sync exception."""
    async with AsyncSessionLocal() as session:
        row = await session.get(SourceRecord, UUID(source_id))
        if row is not None:
            row.status = "error"
            row.error = error
            await session.commit()


@router.post("/sources", response_model=SourceSummary, status_code=201)
async def create_source(
    req: SourceCreateRequest, background: BackgroundTasks
) -> SourceSummary:
    """Register a new source and kick off its first background sync.

    Local folders outside ``ALLOWED_INGEST_ROOTS`` are refused with 403
    before any row is written (#25).
    """
    require_allowed_source(req.source)
    async with AsyncSessionLocal() as session:
        row = SourceRecord(
            type=req.source.type,
            label=req.label,
            folder_path=getattr(req.source, "folder_path", None),
            folder_id=getattr(req.source, "folder_id", None),
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)

    background.add_task(_run_source_sync, str(row.id))
    return _summary(row)


@router.get("/sources", response_model=SourceListResponse)
async def list_sources() -> SourceListResponse:
    """List every connected source, newest first, with live sync status."""
    async with AsyncSessionLocal() as session:
        stmt = select(SourceRecord).order_by(SourceRecord.created_at)
        rows = (await session.execute(stmt)).scalars().all()
    return SourceListResponse(sources=[_summary(row) for row in rows])


@router.post("/sources/{source_id}/sync", response_model=SourceSummary)
async def sync_source(source_id: str, background: BackgroundTasks) -> SourceSummary:
    """Manually re-sync one source ("refresh")."""
    store = _progress_store(source_id)
    if store["state"] == "running":
        raise HTTPException(status_code=409, detail="This source is already syncing")

    async with AsyncSessionLocal() as session:
        row = await session.get(SourceRecord, UUID(source_id))
        if row is None:
            raise HTTPException(status_code=404, detail="Source not found")

    # Re-checked on every sync: a row created before the allowlist existed
    # (or before ALLOWED_INGEST_ROOTS was narrowed) must not keep reading
    # a now-disallowed folder (#25).
    require_allowed_source(_source_config(row))
    store.reset(state="running")
    background.add_task(_run_source_sync, source_id)
    return _summary(row)


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(source_id: str) -> None:
    """Disconnect a source: delete its chunks and wiki pages, then the source.

    Reconciling against an empty folder listing is exactly "forget every
    file of this source", wiki pages included (#103).
    """
    async with AsyncSessionLocal() as session:
        async with session.begin():
            row = await session.get(SourceRecord, UUID(source_id))
            if row is None:
                raise HTTPException(status_code=404, detail="Source not found")
            await reconcile_source_row(session, row, present=())
            await session.delete(row)
    _source_progress.pop(source_id, None)
