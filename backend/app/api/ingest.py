"""Ingestion endpoints: typed folder/Drive ingest, browser upload, status.

Owns the process-local ingest job state (an :class:`IngestStatusStore`
built on the shared :class:`~app.core.jobs.StatusStore`) and the
background-task wrappers FastAPI schedules. Successful local-folder
ingests auto-start the watcher and request the debounced wiki compile
(a no-op unless ``WIKI_AUTO_COMPILE_ENABLED`` is set) —
those cross-feature calls go through the :mod:`app.api.watcher` and
:mod:`app.api.wiki` module attributes so each module stays independently
patchable in tests.
"""

import asyncio
import logging
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path, PureWindowsPath

from fastapi import (
    APIRouter,
    BackgroundTasks,
    File,
    Form,
    HTTPException,
    UploadFile,
)

from app.api import watcher, wiki
from app.api.google_drive import _require_google_drive_enabled
from app.connectors.local_folder import SUPPORTED_SUFFIXES as SUPPORTED_UPLOAD_SUFFIXES
from app.core.config import settings
from app.core.jobs import StatusStore
from app.core.path_policy import (
    IngestPathNotAllowedError,
    require_allowed_ingest_path,
)
from app.models.schemas import (
    GoogleDriveSourceConfig,
    IngestDefaultsResponse,
    IngestRequest,
    LocalSourceConfig,
    SourceConfig,
)
from app.services.ingestion import IngestService

logger = logging.getLogger(__name__)

router = APIRouter()

UPLOAD_TEMP_PREFIX = "personal-copilot-upload-"

# Form-parser ceiling for ``POST /ingest/upload`` (#101). Starlette stops a
# multipart form at 1,000 files / 1,000 fields by default with its own 400,
# which would pre-empt ``MAX_UPLOAD_FILES`` (each file also sends one
# ``relative_paths`` field). Raised far above any configurable cap so the
# count check in the route answers with its 413 instead; the request body is
# already bounded by ``MAX_UPLOAD_TOTAL_MB`` (``app.core.request_guards``).
UPLOAD_FORM_PART_CEILING = 100_000


def _terminal_fields(files: list[dict]) -> dict:
    """Pick the finished job's ``state`` / ``failed`` / ``error`` from its files.

    Three terminal states (#160), so the UI never calls a mostly-successful
    upload a failure:

    * ``"done"`` — no file failed (including an empty job);
    * ``"partial"`` — at least one file added *and* at least one skipped or
      failed. Not an error: ``documents`` and ``failed`` carry both counts;
    * ``"error"`` — files were attempted and none was added.

    ``.get`` because older callers (and some tests) pass file rows without a
    ``status`` key; those count as neither added nor failed.
    """
    failed = sum(1 for item in files if item.get("status") == "failed")
    added = sum(1 for item in files if item.get("status") == "ingested")
    if failed and not added:
        return {
            "state": "error",
            "failed": failed,
            "error": f"None of the {failed} file(s) could be added",
        }
    return {"state": "partial" if failed else "done", "failed": failed, "error": None}


class IngestStatusStore(StatusStore):
    """Status store with domain methods matching the `/ingest/status` contract."""

    def __init__(self) -> None:
        super().__init__(
            {
                "state": "idle",
                "progress": 0,
                "folder_label": None,
                "documents": 0,
                "documents_done": 0,
                "chunks": 0,
                "files": [],
                # Files that were skipped or failed in the finished job (#160).
                "failed": 0,
                "error": None,
            }
        )

    def reset_running(self, folder_label: str | None = None) -> None:
        """Force-start a new job, clearing artifacts from the previous one."""
        self.reset(state="running", folder_label=folder_label)

    def start_running(self, folder_label: str | None = None) -> bool:
        """Start a job only if no other ingest is currently running."""
        with self._lock:
            if self._status["state"] == "running":
                return False
            self.reset(state="running", folder_label=folder_label)
            return True

    def set_initial_files(self, files: list[dict]) -> None:
        """Record upload files that were rejected before ingestion started."""
        self.update(files=deepcopy(files))

    def mark_scanned(self, total: int) -> None:
        """Record the file count discovered by the connector scan step."""
        self.update(documents=total, progress=5)

    def mark_progress(self, done: int, total: int) -> None:
        """Move the progress bar through the embedding phase."""
        with self._lock:
            self._status["documents_done"] = done
            self._status["documents"] = total
            if total > 0:
                self._status["progress"] = 5 + int((done / total) * 90)

    def complete(self, result: dict) -> None:
        """Store final service counts for a normal folder ingest."""
        files = result.get("files", [])
        self.update(
            progress=100,
            documents=result["documents"],
            documents_done=result["documents"],
            chunks=result["chunks"],
            files=deepcopy(files),
            **_terminal_fields(files),
        )

    def complete_uploaded(self, files: list[dict]) -> None:
        """Store final counts for an uploaded folder ingest."""
        self.update(
            progress=100,
            documents=sum(1 for item in files if item["status"] == "ingested"),
            documents_done=len(files),
            chunks=sum(item["chunks"] for item in files),
            files=deepcopy(files),
            **_terminal_fields(files),
        )

    def fail(self, error: str) -> None:
        """Surface a background-task failure on the polling endpoint."""
        self.update(state="error", error=error)


# Process-local ingestion state. The app is single-process and
# single-user, so a lightweight in-memory store is enough.
_ingest_status = IngestStatusStore()


async def _cleanup_orphan_upload_dirs() -> None:
    """Remove temp upload folders left behind by interrupted server processes."""
    temp_root = Path(tempfile.gettempdir())
    for path in temp_root.glob(f"{UPLOAD_TEMP_PREFIX}*"):
        if path.is_dir():
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)


def _on_progress(file_path: str, done: int, total: int) -> None:
    """Progress callback handed to :meth:`IngestService.ingest_folder`.

    Two event shapes:

    * ``file_path == "scanned"`` is the post-scan event: we now know the
      total file count, so we can jump the progress bar to 5%.
    * Otherwise it's a real path with ``done`` files complete out of
      ``total``; we map this linearly onto the 5–95% band so the bar
      reserves the last 5% for the database write at the end.
    """
    if file_path == "scanned":
        _ingest_status.mark_scanned(total)
        return
    _ingest_status.mark_progress(done, total)


async def _dispatch_ingest(
    req_or_folder: IngestRequest | str, source_type: str | None
) -> tuple[dict, str | None]:
    """Run the right ingest for a typed request or a legacy folder path.

    Returns:
        ``(service result, folder to watch afterwards or None)`` — only
        local-folder ingests get a watcher.
    """
    if isinstance(req_or_folder, IngestRequest):
        result = await IngestService().ingest_source(
            req_or_folder.source,
            progress=_on_progress,
        )
        if isinstance(req_or_folder.source, LocalSourceConfig):
            return result, req_or_folder.source.folder_path
        return result, None
    result = await IngestService().ingest_folder(
        req_or_folder,
        source_type or "local",
        progress=_on_progress,
    )
    return result, req_or_folder if (source_type or "local") == "local" else None


async def _run_ingest(
    req_or_folder: IngestRequest | str,
    source_type: str | None = None,
) -> None:
    """Background-task wrapper around :meth:`IngestService.ingest_folder`.

    Maintains the process-local status store end-to-end. The wrapper is
    what FastAPI schedules via ``BackgroundTasks``; the actual business
    logic stays in :class:`~app.services.ingestion.IngestService` so
    tests can drive it without an HTTP boundary.
    """
    log_target: object = (
        req_or_folder.source
        if isinstance(req_or_folder, IngestRequest)
        else req_or_folder
    )
    try:
        result, watched_folder = await _dispatch_ingest(req_or_folder, source_type)
        _ingest_status.complete(result)
        if watched_folder is not None:
            watcher._ensure_watcher_for_folder(watched_folder)
        wiki._schedule_wiki_compile()
    except Exception as exc:
        # Catch-all because this is a background task: an uncaught
        # exception here would vanish into the FastAPI event loop with
        # no way for the user to see what went wrong. We log the
        # traceback AND surface the short ``str(exc)`` on the polling
        # endpoint so the UI can show it inline.
        logger.exception("ingest failed for %s", log_target)
        _ingest_status.fail(str(exc))


async def _run_uploaded_ingest(
    folder_path: str,
    folder_label: str,
    initial_files: list[dict],
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> None:
    """Ingest a temporary upload folder, then remove the temp tree.

    Browser folder pickers provide file bytes and relative paths, not an
    absolute host path. The upload endpoint writes those bytes into a
    temporary folder and this task runs the normal local-folder ingest
    over that tree.
    """
    try:
        result = await IngestService().ingest_folder(
            folder_path,
            "local",
            progress=_on_progress,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        files = [*initial_files, *result.get("files", [])]
        _ingest_status.complete_uploaded(files)
        wiki._schedule_wiki_compile()
    except Exception as exc:
        logger.exception("uploaded ingest failed for %s", folder_label)
        _ingest_status.fail(str(exc))
    finally:
        await asyncio.to_thread(shutil.rmtree, folder_path, ignore_errors=True)


def _safe_relative_path(path: str) -> Path | None:
    """Return a safe relative path for uploaded files, or ``None``.

    Browsers send `webkitRelativePath` for folder uploads. We reject
    absolute paths and parent traversal so a malicious client cannot
    write outside the temporary ingest folder.
    """
    if not path.strip() or path == ".":
        return None
    normalized_path = path.replace("\\", "/")
    if normalized_path.startswith("/"):
        return None
    windows_candidate = PureWindowsPath(normalized_path)
    if windows_candidate.drive or windows_candidate.anchor:
        return None
    candidate = Path(normalized_path)
    if candidate.is_absolute() or candidate.anchor or ".." in candidate.parts:
        return None
    return candidate


def _save_upload_file(upload: UploadFile, destination: Path, max_bytes: int) -> None:
    """Stream one uploaded file to disk while enforcing a byte limit.

    Runs inside ``asyncio.to_thread`` because it performs blocking file
    I/O. The function never materializes the whole upload in memory.
    """
    bytes_written = 0
    upload.file.seek(0)
    try:
        with destination.open("wb") as output:
            while chunk := upload.file.read(1024 * 1024):
                bytes_written += len(chunk)
                if bytes_written > max_bytes:
                    raise ValueError("file too large")
                output.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def _effective_chunk_settings(
    chunk_size: int | None, chunk_overlap: int | None
) -> tuple[int, int]:
    """Resolve optional upload chunk settings against configured defaults."""
    effective_size = chunk_size if isinstance(chunk_size, int) else settings.chunk_size
    effective_overlap = (
        chunk_overlap if isinstance(chunk_overlap, int) else settings.chunk_overlap
    )
    return effective_size, effective_overlap


def require_allowed_source(source: SourceConfig) -> None:
    """Reject local folders outside ``ALLOWED_INGEST_ROOTS`` with HTTP 403 (#25).

    Shared by ``/ingest`` and ``/sources`` so both entry points enforce the
    same allowlist. Google Drive sources carry no host path and pass through.

    Raises:
        HTTPException: 403 when the resolved folder is not inside an allowed
            root (symlinks and ``..`` are resolved first).
    """
    if not isinstance(source, LocalSourceConfig):
        return
    try:
        require_allowed_ingest_path(source.folder_path)
    except IngestPathNotAllowedError as exc:
        logger.warning("refused ingest outside allowlist: %s", source.folder_path)
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/ingest")
async def ingest(req: IngestRequest, background: BackgroundTasks) -> dict:
    """Kick off a re-ingest and return immediately.

    The actual work runs in a ``BackgroundTask`` so the HTTP request
    doesn't block on a multi-minute ingest. The frontend then polls
    ``/ingest/status`` for progress.
    """
    # Checked before the job slot is claimed so a refused path never shows
    # up as a "running" ingest on the status endpoint.
    require_allowed_source(req.source)
    folder_label = getattr(req.source, "folder_path", None)
    if isinstance(req.source, GoogleDriveSourceConfig):
        _require_google_drive_enabled()
        folder_label = f"Google Drive: {req.source.folder_id}"
    if not _ingest_status.start_running(folder_label):
        raise HTTPException(
            status_code=409,
            detail="An ingestion job is already running",
        )
    background.add_task(_run_ingest, req)
    return {"status": "started"}


def _upload_failure(file_path: str, error: str) -> dict:
    """Build the per-file "failed" artifact shown in the upload results."""
    return {"file_path": file_path, "status": "failed", "chunks": 0, "error": error}


async def _stage_upload(
    upload: UploadFile, raw_relative: str, tmp_root: Path, max_bytes: int
) -> dict | None:
    """Write one uploaded file under ``tmp_root``; return a failure or ``None``.

    Unsafe paths, unsupported suffixes and oversize files become failed
    artifacts (so the user sees what was skipped) instead of errors; any
    other exception propagates and aborts staging.
    """
    relative = _safe_relative_path(raw_relative)
    if relative is None:
        return _upload_failure(raw_relative, "Unsafe file path")
    if relative.suffix.lower() not in SUPPORTED_UPLOAD_SUFFIXES:
        return _upload_failure(str(relative), "Unsupported file type")
    destination = tmp_root / relative
    await asyncio.to_thread(destination.parent.mkdir, parents=True, exist_ok=True)
    try:
        await asyncio.to_thread(_save_upload_file, upload, destination, max_bytes)
    except ValueError as exc:
        if str(exc) != "file too large":
            raise
        await asyncio.to_thread(destination.unlink, missing_ok=True)
        return _upload_failure(
            str(relative), f"File exceeds {settings.max_upload_file_mb} MB limit"
        )
    return None


async def _stage_uploads(
    files: list[UploadFile], relative_paths: list[str], tmp_root: Path
) -> list[dict]:
    """Stage every upload into ``tmp_root``; return the per-file failures.

    ``relative_paths[i]`` pairs with ``files[i]``; when the browser sent
    fewer paths than files we fall back to the upload's own filename.
    """
    max_upload_bytes = settings.max_upload_file_mb * 1024 * 1024
    failures: list[dict] = []
    for index, upload in enumerate(files):
        raw_relative = (
            relative_paths[index]
            if index < len(relative_paths)
            else upload.filename or f"file-{index}"
        )
        failure = await _stage_upload(upload, raw_relative, tmp_root, max_upload_bytes)
        if failure is not None:
            failures.append(failure)
    return failures


def _require_valid_chunk_window(
    chunk_size: int | None, chunk_overlap: int | None
) -> None:
    """Reject (400) per-upload chunk settings the splitter can't honour."""
    effective_size, effective_overlap = _effective_chunk_settings(
        chunk_size, chunk_overlap
    )
    if effective_overlap >= effective_size:
        raise HTTPException(
            status_code=400, detail="chunk_overlap must be smaller than chunk_size"
        )


def _require_file_count_within_cap(files: list[UploadFile]) -> None:
    """Reject (413) an upload with more than ``MAX_UPLOAD_FILES`` files (#101).

    Called before the ingest slot is claimed and before the temp folder
    exists, so a refused upload stages nothing and never shows as running.
    """
    if len(files) > settings.max_upload_files:
        raise HTTPException(
            status_code=413,
            detail=(
                f"This upload has {len(files):,} files; the limit is "
                f"{settings.max_upload_files:,} (MAX_UPLOAD_FILES). Upload a "
                "smaller folder, or add it as a source instead."
            ),
        )


def _claim_ingest_slot(folder_label: str | None) -> None:
    """Mark an ingest as running, or 409 if one is already in progress."""
    if not _ingest_status.start_running(folder_label):
        raise HTTPException(
            status_code=409, detail="An ingestion job is already running"
        )


@router.post(
    "/ingest/upload",
    form_limits={
        "max_files": UPLOAD_FORM_PART_CEILING,
        "max_fields": UPLOAD_FORM_PART_CEILING + 16,
    },
)
async def ingest_upload(
    background: BackgroundTasks,
    folder_label: str = Form("Selected folder"),
    relative_paths: list[str] = Form(default=[]),
    files: list[UploadFile] = File(...),
    chunk_size: int | None = Form(default=None),
    chunk_overlap: int | None = Form(default=None),
) -> dict:
    """Accept browser-selected folder files and start an ingest job.

    The frontend sends every selected file plus its relative path inside
    the folder. Unsupported formats are reported as failed artifacts so
    the user can see exactly what was skipped. More than
    ``MAX_UPLOAD_FILES`` files is a 413 (#101); the body's total size is
    capped before this runs, by ``UploadLimitMiddleware``.
    """
    _require_file_count_within_cap(files)
    _require_valid_chunk_window(chunk_size, chunk_overlap)
    _claim_ingest_slot(folder_label)
    tmp_root = Path(tempfile.mkdtemp(prefix=UPLOAD_TEMP_PREFIX))
    try:
        initial_files = await _stage_uploads(files, relative_paths, tmp_root)
    except Exception:
        # Staging blew up mid-way: surface it on /ingest/status and drop the
        # half-written temp tree before re-raising to the client.
        _ingest_status.fail("Upload staging failed")
        await asyncio.to_thread(shutil.rmtree, tmp_root, ignore_errors=True)
        raise

    _ingest_status.set_initial_files(initial_files)
    background.add_task(
        _run_uploaded_ingest,
        str(tmp_root),
        folder_label,
        initial_files,
        chunk_size,
        chunk_overlap,
    )
    return {"status": "started"}


@router.get("/ingest/defaults", response_model=IngestDefaultsResponse)
async def ingest_defaults() -> IngestDefaultsResponse:
    """Return the server's chunking defaults (``CHUNK_SIZE`` / ``CHUNK_OVERLAP``).

    The Settings page reads these instead of hard-coding its own numbers
    (#160), so the UI's "default" can never drift from what the backend
    actually uses. Read per request, never cached: no I/O, so it is cheap.
    """
    return IngestDefaultsResponse(
        chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap
    )


@router.get("/ingest/status")
async def ingest_status() -> dict:
    """Return a snapshot of the current ingest status.

    Returns a deep copy so the caller can't mutate process-local status
    by accident. The frontend polls this every second; cheap because the
    dict is tiny and never touches the database.
    """
    return _ingest_status.snapshot()
