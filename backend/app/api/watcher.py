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

Sources (#175): when the watched folder is a connected source's folder,
changes are written under that source's ``source_id`` (so its rows are
replaced in place, never duplicated), and the poll loop starts by
reconciling each such source against the folder once, which forgets files
deleted while the watcher was stopped. Rows without a source (one-off
``/ingest`` folders, uploads) cannot be attributed to a folder, so start-up
reconciliation leaves them alone; deletions seen while running still
remove them.
"""

import asyncio
import logging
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


async def _owning_source_ids(folder_path: Path) -> list[UUID]:
    """Return the local sources whose folder is ``folder_path`` (resolved).

    A database error is logged and treated as "no owner": the batch then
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
        logger.warning("could not look up sources for %s", folder_path, exc_info=True)
        return []
    target = folder_path.resolve()
    return [sid for sid, path in rows if path and Path(path).resolve() == target]


async def _reconcile_watched_folder(folder_path: Path) -> list[str]:
    """Forget files deleted from each source watching ``folder_path``.

    Runs once when the poll loop starts. A folder that cannot be listed, or
    any other failure, is logged and skipped: deleting nothing is the safe
    answer (#175), and the loop must still start (#259).

    Returns:
        Every removed source-relative path (for logging and tests).
    """
    removed: list[str] = []
    for source_id in await _owning_source_ids(folder_path):
        try:
            present = await asyncio.to_thread(present_relative_paths, folder_path)
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    row = await session.get(SourceRecord, source_id)
                    if row is not None:
                        removed += await reconcile_source_row(session, row, present)
        except Exception:
            # Any failure for this folder is logged and skipped: the poll
            # loop runs after this, and must start whatever went wrong here
            # (#259; e.g. a listing error nobody anticipated).
            logger.warning(
                "watcher start: not reconciling %s", folder_path, exc_info=True
            )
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


async def _watcher_ingest(paths: list[Path], folder_path: Path) -> None:
    """Process one settled batch of changed files, then request one wiki refresh.

    Files run sequentially so a bulk change doesn't flood the local
    embedding model; one failing file is logged and skipped without
    dropping the rest. The wiki is scheduled once per batch, and only if
    at least one file actually changed the index (#36).
    """
    ingest_service = IngestService()
    # Each owning source keeps its own copy; no owner = un-owned rows.
    owners: list[UUID | None] = [*await _owning_source_ids(folder_path)] or [None]
    succeeded = False
    for path in paths:
        for owner in owners:
            synced = await _sync_one_path(ingest_service, path, folder_path, owner)
            succeeded = synced or succeeded
    if succeeded:
        wiki._schedule_wiki_compile()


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
