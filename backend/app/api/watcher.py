"""Folder-watcher lifecycle endpoints and the polling loop.

Owns the process-local watcher state (the :class:`WatcherService`
instance, its folder, and the poll-loop :class:`SingletonTask`) plus the
safety rule that keeps watching focused on user documents: external
folders and this repo's gitignored ``workspace/`` are allowed, the
application source tree is not.

Watcher-detected changes re-ingest a single file and then request the
debounced wiki auto-compile via :mod:`app.api.wiki` (opt-in through
``WIKI_AUTO_COMPILE_ENABLED``).
"""

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException

from app.api import wiki
from app.core.config import settings
from app.core.jobs import SingletonTask
from app.models.schemas import WatcherStatusResponse
from app.services.ingestion import IngestService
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


async def _watcher_ingest(path: Path, folder_path: Path) -> None:
    """Re-index or delete one changed local file, then schedule wiki refresh."""
    ingest_service = IngestService()
    try:
        path_exists = await asyncio.to_thread(path.exists)
        if path_exists:
            await ingest_service.ingest_local_path(
                folder_path=folder_path,
                file_path=path,
            )
        else:
            await ingest_service.delete_local_path(
                folder_path=folder_path,
                file_path=path,
            )
        wiki._schedule_wiki_compile()
    except Exception:
        logger.exception("watcher failed to process path %s", path)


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
            on_change=lambda path: _watcher_ingest(path, watched_path),
        )
        _watcher_folder_path = watched_path
    _watcher.start()
    _watcher_task.ensure(_watcher_loop)


async def _watcher_loop() -> None:
    """Poll the configured watcher until it is stopped or cancelled."""
    if _watcher is None:
        return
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
        on_change=lambda path: _watcher_ingest(path, docs_folder),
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
