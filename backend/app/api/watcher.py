"""Folder-watcher lifecycle endpoints and the polling loop.

Owns the process-local watcher state (the :class:`WatcherService`
instance, its folder, and the poll-loop :class:`SingletonTask`) plus the
safety rule that keeps watching focused on user documents: external
folders and this repo's gitignored ``workspace/`` are allowed, the
application source tree is not.

Watcher-detected changes arrive as one settled batch per bulk edit (see
:class:`WatcherService`); each file is re-ingested or deleted, then ONE
debounced wiki auto-compile is requested via :mod:`app.api.wiki` (opt-in through
``WIKI_AUTO_COMPILE_ENABLED``).

Sources (#175, #260): the watched folder is normally ``DOCS_FOLDER`` and
sources are folders inside it (or the watched folder itself). A changed
file inside a source folder is written as that source's file: path
relative to the source folder, the source's ``source_id``, so its rows are
replaced in place, never duplicated; nested sources resolve to the
innermost. While the watcher writes, it claims the source (state
``watching``) the way a sync does (#259), and a source that is syncing or
being deleted is skipped. A file in no source is indexed relative to the
watched folder with no source id. The poll loop starts by reconciling each
source inside the watched folder once, which forgets files deleted while
the watcher was stopped. Rows without a source (one-off ``/ingest``
folders, uploads) cannot be attributed to a folder, so start-up
reconciliation leaves them alone; deletions seen while running still
remove them.
"""

import asyncio
import logging
import os
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api import wiki
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.jobs import SingletonTask
from app.models.schemas import WatcherStatusResponse
from app.models.source import SourceRecord
from app.services.ingestion import IngestService
from app.services.reconcile import present_relative_paths, reconcile_source_row
from app.services.watcher import WatcherService

logger = logging.getLogger(__name__)

router = APIRouter()

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PROJECT_WORKSPACE = (PROJECT_ROOT / "workspace").resolve()
WATCHER_PROJECT_SOURCE_DETAIL = (
    "Watcher can only monitor uploaded document folders or workspace/."
)
WATCHER_POLL_SECONDS = 2.0

_watcher: WatcherService | None = None
_watcher_folder_path: Path | None = None
_watcher_task = SingletonTask()


def _is_relative_to(path: Path, parent: Path) -> bool:
    """Return whether ``path`` sits under ``parent``."""
    return path.is_relative_to(parent)


def _watcher_folder_allowed(folder_path: Path) -> bool:
    """Keep file watching focused on user documents, not app source files.

    External absolute paths are valid because a user may keep documents
    outside this repo. Paths inside the repo are only valid when they sit
    under the gitignored ``workspace/`` folder that CLAUDE.md reserves for
    personal documents.
    """
    resolved_folder = folder_path.resolve()
    if not _is_relative_to(resolved_folder, PROJECT_ROOT):
        return True
    return _is_relative_to(resolved_folder, PROJECT_WORKSPACE)


def _require_watchable_folder(folder_path: Path) -> Path:
    """Validate manual watcher targets and return their resolved path."""
    resolved_folder = folder_path.resolve()
    if not _watcher_folder_allowed(resolved_folder):
        raise HTTPException(status_code=400, detail=WATCHER_PROJECT_SOURCE_DETAIL)
    return resolved_folder


# (source id, resolved folder) of every local source.
LocalSources = list[tuple[UUID, Path]]

# Live state a source's progress store holds while the watcher writes one of
# its files (#260). Distinct from "running" so the watcher releases only its
# own claim: a sync that starts meanwhile resets the store to "running", and
# that claim must survive the watcher finishing.
WATCHING = "watching"


async def _local_sources() -> LocalSources:
    """Every local source with its resolved folder.

    A database error is logged and treated as "no sources": the batch then
    falls back to un-owned rows instead of being dropped.
    """
    try:
        async with AsyncSessionLocal() as session:
            rows = (
                await session.execute(
                    select(SourceRecord.id, SourceRecord.folder_path).where(
                        SourceRecord.type == "local"
                    )
                )
            ).all()
    except (SQLAlchemyError, OSError):
        logger.warning("could not look up sources", exc_info=True)
        return []
    return [(sid, Path(path).resolve()) for sid, path in rows if path]


def _owners_of(path: Path, sources: LocalSources) -> tuple[Path, list[UUID]] | None:
    """The most specific source folder holding ``path``, and its sources.

    Folders are compared by path components, so ``probe2/x.md`` is not in
    source ``probe``. Nested sources resolve to the innermost folder (#260);
    two sources registered on that same folder each get the change. The
    path is not resolved: a deleted file has nothing to resolve, and a link
    is judged later, by ingestion (#259).

    Returns:
        ``(source_folder, source_ids)``, or ``None`` when no source holds it.
    """
    absolute = Path(os.path.abspath(path))
    matches = [
        (folder, sid) for sid, folder in sources if absolute.is_relative_to(folder)
    ]
    if not matches:
        return None
    folder = max((folder for folder, _ in matches), key=lambda f: len(f.parts))
    return folder, [sid for f, sid in matches if f == folder]


def _claim_source(source_id: UUID) -> bool:
    """Mark a source as written by the watcher, unless a sync or delete has it.

    Holding the claim makes ``DELETE /sources/{id}`` and a manual sync answer
    409 while the watcher writes, and the admin guard count it as a source
    sync (#260).
    """
    # Imported here: ``app.api.ingest`` imports this module, and ``sources``
    # imports ``ingest``, so a module-level import would be circular.
    from app.api import sources as sources_api

    store = sources_api._progress_store(str(source_id))
    return store.try_claim(WATCHING, busy=sources_api._BUSY_STATES)


def _release_source(source_id: UUID) -> None:
    """Drop the watcher's claim, but never one a sync took over meanwhile."""
    from app.api import sources as sources_api

    key = str(source_id)
    store = sources_api._source_progress.get(key)
    if store is not None and store["state"] == WATCHING:
        sources_api._source_progress.pop(key, None)


async def _reconcile_source_folder(source_id: UUID, source_folder: Path) -> list[str]:
    """Reconcile one source against its folder; any failure is logged, not raised."""
    if not _claim_source(source_id):
        logger.info("watcher start: source %s is busy; not reconciling", source_id)
        return []
    try:
        present = await asyncio.to_thread(present_relative_paths, source_folder)
        async with AsyncSessionLocal() as session:
            async with session.begin():
                row = await session.get(SourceRecord, source_id)
                if row is None:
                    return []
                return await reconcile_source_row(session, row, present)
    except Exception:
        # Any failure for this folder is logged and skipped: the poll loop
        # runs after this, and must start whatever went wrong here (#259).
        logger.warning(
            "watcher start: not reconciling %s", source_folder, exc_info=True
        )
        return []
    finally:
        _release_source(source_id)


async def _reconcile_watched_folder(folder_path: Path) -> list[str]:
    """Forget files deleted from each source inside the watched folder.

    Runs once when the poll loop starts, for every local source whose folder
    is the watched folder or lies inside it (#260: the watcher normally
    watches ``DOCS_FOLDER`` and sources are folders in it). A source that is
    syncing or being deleted is skipped. A folder that cannot be listed, or
    any other failure, is logged and skipped: deleting nothing is the safe
    answer (#175), and the loop must still start (#259).

    Returns:
        Every removed source-relative path (for logging and tests).
    """
    watched = folder_path.resolve()
    removed: list[str] = []
    for source_id, source_folder in await _local_sources():
        if source_folder.is_relative_to(watched):
            removed += await _reconcile_source_folder(source_id, source_folder)
    if removed:
        logger.info("watcher start: forgot %d removed file(s)", len(removed))
        wiki._schedule_wiki_compile()
    return removed


async def _sync_one_path(
    ingest_service: IngestService,
    path: Path,
    folder_path: Path,
    source_id: UUID | None = None,
) -> bool:
    """Re-index or delete one changed file; return False (logged) on failure."""
    try:
        path_exists = await asyncio.to_thread(path.exists)
        if path_exists:
            await ingest_service.ingest_local_path(
                folder_path=folder_path,
                file_path=path,
                source_id=source_id,
            )
        else:
            await ingest_service.delete_local_path(
                folder_path=folder_path,
                file_path=path,
                source_id=source_id,
            )
    except Exception:
        logger.exception("watcher failed to process path %s", path)
        return False
    return True


async def _forget_ownerless_copy(
    ingest_service: IngestService, path: Path, folder_path: Path
) -> None:
    """Delete un-owned rows filed under the watched-folder-relative path.

    Before #260 the watcher indexed a source's file a second time this way
    (``probe/garage.md``, no source). Removing that copy whenever the file is
    handled as the source's file cleans existing indexes without a migration.
    """
    absolute = Path(os.path.abspath(path))
    if not absolute.is_relative_to(folder_path):
        return
    try:
        await ingest_service.delete_file_chunks(
            relative_path=absolute.relative_to(folder_path).as_posix(),
            source_type="local",
            source_id=None,
        )
    except Exception:
        logger.exception("watcher could not drop the un-owned copy of %s", path)


async def _sync_source_path(
    ingest_service: IngestService,
    path: Path,
    source_folder: Path,
    source_id: UUID,
    folder_path: Path,
) -> bool | None:
    """Handle a changed file as its source's file: same path, same source id.

    Skipped (``None``) while the source syncs or is being deleted: the
    running job owns the source's rows. The sync may already have read the
    file, so the caller hands the path back to the poll loop for a retry
    (#264); once a deleted source is gone, the retry routes it afresh.
    """
    if not _claim_source(source_id):
        logger.info("watcher: source %s is busy; retrying %s later", source_id, path)
        return None
    try:
        synced = await _sync_one_path(ingest_service, path, source_folder, source_id)
        if synced:
            await _forget_ownerless_copy(ingest_service, path, folder_path)
        return synced
    finally:
        _release_source(source_id)


async def _sync_watched_path(
    ingest_service: IngestService,
    path: Path,
    folder_path: Path,
    sources: LocalSources,
) -> bool | None:
    """Route one changed file to its owning source, or index it un-owned.

    A file inside a source folder belongs to the innermost such source
    (#260). Any other file keeps the pre-#260 behaviour: a path relative to
    the watched folder and no source id (``docs/ingestion-pipeline.md``).

    Returns:
        Whether the index changed, or ``None`` if an owning source was busy
        and the path must be retried (#264).
    """
    owner = _owners_of(path, sources)
    if owner is None:
        return await _sync_one_path(ingest_service, path, folder_path)
    source_folder, source_ids = owner
    results = [
        await _sync_source_path(
            ingest_service, path, source_folder, source_id, folder_path
        )
        for source_id in source_ids
    ]
    if None in results:
        return None
    return any(results)


async def _watcher_ingest(paths: list[Path], folder_path: Path) -> list[Path]:
    """Process one settled batch of changed files, then request one wiki refresh.

    Files run sequentially so a bulk change doesn't flood the local
    embedding model; one failing file is logged and skipped without
    dropping the rest. The wiki is scheduled once per batch, and only if
    at least one file actually changed the index (#36).

    Returns:
        The paths skipped because their source was busy; the poll loop
        queues them again for a later poll (#264).
    """
    ingest_service = IngestService()
    sources = await _local_sources()
    watched = folder_path.resolve()
    succeeded = False
    retry: list[Path] = []
    for path in paths:
        synced = await _sync_watched_path(ingest_service, path, watched, sources)
        if synced is None:
            retry.append(path)
        succeeded = bool(synced) or succeeded
    if succeeded:
        wiki._schedule_wiki_compile()
    return retry


def _ensure_watcher_for_folder(folder_path: str | Path) -> None:
    """Start or retarget the watcher after a successful local-folder ingest."""
    global _watcher, _watcher_folder_path

    watched_path = Path(folder_path).resolve()
    if not _watcher_folder_allowed(watched_path):
        logger.info("skipping watcher for project source folder: %s", watched_path)
        return
    if _watcher is None or _watcher_folder_path != watched_path:
        _watcher = WatcherService(
            folder_path=watched_path,
            on_batch=lambda paths: _watcher_ingest(paths, watched_path),
        )
        _watcher_folder_path = watched_path
    _watcher.start()
    _watcher_task.ensure(_watcher_loop)


async def _watcher_loop() -> None:
    """Reconcile once, then poll the watcher until it is stopped or cancelled."""
    if _watcher is None:
        return
    if _watcher_folder_path is not None:
        await _reconcile_watched_folder(_watcher_folder_path)
    while _watcher.status().state == "running":
        try:
            await _watcher.poll_once()
        except Exception as exc:
            logger.exception("watcher polling failed")
            if _watcher is not None:
                _watcher.mark_error(str(exc))
        await asyncio.sleep(WATCHER_POLL_SECONDS)


def _default_watcher() -> WatcherService:
    """Build a watcher for the configured ``DOCS_FOLDER`` (manual start/stop)."""
    docs_folder = _require_watchable_folder(Path(settings.docs_folder))
    return WatcherService(
        folder_path=docs_folder,
        on_batch=lambda paths: _watcher_ingest(paths, docs_folder),
    )


@router.post("/watcher/start", response_model=WatcherStatusResponse)
async def watcher_start() -> WatcherStatusResponse:
    """Start the local watcher polling loop manually."""
    global _watcher, _watcher_folder_path
    if _watcher is None:
        _watcher = _default_watcher()
        _watcher_folder_path = _watcher.folder_path
    status = _watcher.start()
    _watcher_task.ensure(_watcher_loop)
    return WatcherStatusResponse(**status.__dict__)


@router.post("/watcher/stop", response_model=WatcherStatusResponse)
async def watcher_stop() -> WatcherStatusResponse:
    """Stop the local watcher polling loop."""
    global _watcher, _watcher_folder_path
    if _watcher is None:
        _watcher = _default_watcher()
        _watcher_folder_path = _watcher.folder_path
    status = _watcher.stop()
    _watcher_task.cancel()
    return WatcherStatusResponse(**status.__dict__)


@router.get("/watcher/status", response_model=WatcherStatusResponse)
async def watcher_status() -> WatcherStatusResponse:
    """Return current watcher state."""
    if _watcher is None:
        return WatcherStatusResponse(state="idle", folder_path=settings.docs_folder)
    return WatcherStatusResponse(**_watcher.status().__dict__)
