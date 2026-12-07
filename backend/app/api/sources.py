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
endpoint) — there is no per-source watcher. The global watcher
(``app/api/watcher.py``) writes a changed file inside a source folder as
that source's file, holding the source's claim (state ``watching``) while
it does, so a sync or delete answers 409 meanwhile (#260).
"""

import logging
import os
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select

from app.api.google_drive import _require_google_drive_enabled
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
from app.services.reconcile import reconcile_source, reconcile_source_row

logger = logging.getLogger(__name__)

router = APIRouter()

# Keyed by string source id (matches the JSON id every caller works with).
# Created lazily so a source that has never synced still has a well-defined
# "idle" entry to check concurrency against.
_source_progress: dict[str, StatusStore] = {}

# States in which a source belongs to one job: a running sync, a delete in
# progress, or the watcher writing one of its files (#260). A sync or delete
# finding any of them answers 409 (#259).
_BUSY_STATES = frozenset({"running", "deleting", "watching"})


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
    A source claimed by a delete is left alone: ``create_source`` does not
    claim before scheduling, so its first sync can meet a delete (#259).
    """
    store = _progress_store(source_id)
    # No await between this check and the mark: a delete cannot slip in.
    if not store.try_claim("running", busy={"deleting"}):
        return
    async with AsyncSessionLocal() as session:
        row = await session.get(SourceRecord, UUID(source_id))
        if row is None:
            store.update(state="error", error="Source was deleted")
            return
        config = _source_config(row)
    folder = getattr(config, "folder_path", None)
    try:
        result = await IngestService().ingest_source(
            config,
            source_type=row.type,
            progress=_on_progress_for(source_id),
            source_id=UUID(source_id),
        )
        sync_error = _sync_error(result, folder)
        await _record_sync_result(source_id, result, sync_error)
        store.update(
            state="error" if sync_error else "done", progress=100, error=sync_error
        )
    except Exception as exc:
        logger.exception("source sync failed for %s", source_id)
        error = _scrub_folder(str(exc), folder)
        await _record_sync_failure(source_id, error)
        store.update(state="error", error=error)


def _scrub_folder(message: str, folder: str | None) -> str:
    """Strip the source folder's own path from a message (#259).

    Loader and filesystem errors quote absolute paths; the stored error is
    returned by ``GET /sources`` and the MCP ``list_sources`` tool, so it
    names files relative to the source folder instead.
    """
    if not folder:
        return message
    # Longest first: the resolved path may extend the configured one.
    for prefix in sorted({str(Path(folder).resolve()), folder}, key=len, reverse=True):
        message = message.replace(prefix.rstrip(os.sep) + os.sep, "")
    return message


def _sync_error(result: dict, folder: str | None = None) -> str | None:
    """Summarise per-file failures and skips, or ``None`` if every file ingested.

    A per-file failure is caught inside IngestService and reported in
    ``result["files"]`` rather than raised — without this check a source
    where every file failed to embed would still read "done". A skipped
    file (a link pointing outside the folder, #259) is reported the same
    way, so the user learns it was not indexed.
    """
    files = result["files"]
    failed = [f for f in files if f["status"] == "failed"]
    skipped = [f for f in files if f["status"] == "skipped"]
    if failed:
        message = f"{len(failed)} of {len(files)} file(s) failed: {failed[0]['error']}"
    elif skipped:
        first = skipped[0]
        message = (
            f"{len(skipped)} of {len(files)} file(s) skipped: "
            f"{first['file_path']} ({first['error']})"
        )
    else:
        return None
    return _scrub_folder(message, folder)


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
                # Unreachable through the API (delete is refused while a sync
                # runs, #259), but a row removed some other way must not
                # leave this sync's passages behind, owned by no source.
                await reconcile_source(session, UUID(source_id), present=())
                logger.warning(
                    "source %s vanished mid-sync; dropped its rows", source_id
                )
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


def _parse_source_id(source_id: str) -> UUID:
    """Path dependency: the ``{source_id}`` of every ``/sources/{id}`` route.

    A malformed id names no source, so it is a 404 like an unknown one,
    never the 500 an unguarded ``UUID()`` raised (#259).
    """
    try:
        return UUID(source_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Source not found") from None


SourceId = Annotated[UUID, Depends(_parse_source_id)]


def _require_source_enabled(
    config: LocalSourceConfig | GoogleDriveSourceConfig,
) -> None:
    """404 a Google Drive source while Drive is disabled, like every Drive route.

    Checked on create and on every sync, so a Drive row stored while Drive
    was on cannot be synced after it is turned off (#259).
    """
    if isinstance(config, GoogleDriveSourceConfig):
        _require_google_drive_enabled()


def _busy_detail(store: StatusStore, action: str) -> str:
    """The 409 message for a source another request has claimed."""
    if store["state"] == "deleting":
        return "This source is being deleted."
    if action == "delete":
        return "This source is syncing. Wait for it to finish, then delete it."
    return "This source is already syncing"


@router.post("/sources", response_model=SourceSummary, status_code=201)
async def create_source(
    req: SourceCreateRequest, background: BackgroundTasks
) -> SourceSummary:
    """Register a new source and kick off its first background sync.

    Local folders outside ``ALLOWED_INGEST_ROOTS`` are refused with 403
    (#25), and a Drive source with Drive disabled with 404 (#259), before
    any row is written.
    """
    _require_source_enabled(req.source)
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


async def _get_row(source_id: UUID) -> SourceRecord:
    """Load one source row, or 404."""
    async with AsyncSessionLocal() as session:
        row = await session.get(SourceRecord, source_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Source not found")
    return row


@router.post("/sources/{source_id}/sync", response_model=SourceSummary)
async def sync_source(
    source_id: SourceId, background: BackgroundTasks
) -> SourceSummary:
    """Manually re-sync one source ("refresh").

    The source is claimed (marked running) before the first ``await``, so
    of two simultaneous requests exactly one starts a job; the other, and
    any request during a delete, gets 409 (#259). A refused request drops
    its claim.
    """
    key = str(source_id)
    store = _progress_store(key)
    if not store.try_claim("running", busy=_BUSY_STATES):
        raise HTTPException(status_code=409, detail=_busy_detail(store, "sync"))
    try:
        row = await _get_row(source_id)
        config = _source_config(row)
        _require_source_enabled(config)
        # Re-checked on every sync: a row created before the allowlist
        # existed (or before ALLOWED_INGEST_ROOTS was narrowed) must not
        # keep reading a now-disallowed folder (#25).
        require_allowed_source(config)
    except BaseException:
        _source_progress.pop(key, None)  # nothing started: back to idle
        raise
    background.add_task(_run_source_sync, key)
    return _summary(row)


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(source_id: SourceId) -> None:
    """Disconnect a source: delete its chunks and wiki pages, then the source.

    Refused with 409 while the source syncs (#259): the sync would keep
    writing passages under a source that no longer exists. The delete
    claims the source first, so no sync can start until it is done.
    Reconciling against an empty folder listing is exactly "forget every
    file of this source", wiki pages included (#103).
    """
    key = str(source_id)
    store = _progress_store(key)
    if not store.try_claim("deleting", busy=_BUSY_STATES):
        raise HTTPException(status_code=409, detail=_busy_detail(store, "delete"))
    try:
        async with AsyncSessionLocal() as session:
            async with session.begin():
                row = await session.get(SourceRecord, source_id)
                if row is None:
                    raise HTTPException(status_code=404, detail="Source not found")
                await reconcile_source_row(session, row, present=())
                await session.delete(row)
    finally:
        # Deleted, missing or failed: either way no claim may linger.
        _source_progress.pop(key, None)
