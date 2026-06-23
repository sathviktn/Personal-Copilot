"""Personal Copilot FastAPI entrypoint.

Wires the Phase 2 API surface: health, ingest progress, wiki compile,
watcher controls, and grounded query. The app's lifespan handler runs
:func:`~app.core.database.init_db` on startup so pgvector is installed
and tables exist before the first request.

Query behavior delegates to :class:`app.services.rag_service.RagService`
so the strict-grounding contract is isolated and testable: retrieve wiki
chunks first, fall back to raw chunks, and refuse when the answer is not
in the indexed context.
"""

import asyncio
import logging
import secrets
import shutil
import tempfile
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from threading import RLock

import httpx
from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from langchain_core.documents import Document
from langchain_ollama import ChatOllama
from sqlalchemy import text

from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine, init_db
from app.models.chunk import ChunkRecord
from app.models.schemas import (
    GoogleDriveAuthCallbackResponse,
    GoogleDriveAuthUrlResponse,
    GoogleDriveSourceConfig,
    GoogleDriveStatusResponse,
    HealthResponse,
    IngestRequest,
    LocalSourceConfig,
    QueryRequest,
    QueryResponse,
    WatcherStatusResponse,
    WikiCompileResponse,
    WikiStatusResponse,
)
from app.services.google_drive_auth import (
    GoogleDriveAuthError,
    GoogleDriveAuthService,
)
from app.services.ingestion import IngestService
from app.services.rag_service import (
    MODE_CONFIGS,
    REFUSAL,
    OllamaAnswerer,
    RagService,
)
from app.services.rag_service import (
    _build_retrieval_query as _rag_retrieval_query,
)
from app.services.rag_service import (
    _merge_current_artifact_results as _rag_merge_current_artifact_results,
)
from app.services.rag_service import (
    _system_prompt_for_mode as _rag_system_prompt_for_mode,
)
from app.services.retrieval import RetrievalService
from app.services.watcher import WatcherService
from app.services.wiki_compiler import WikiCompiler

logger = logging.getLogger(__name__)

# Surfaced in ``/health`` so the frontend can warn when API and UI fall
# out of sync after a deploy. Bump on every breaking schema change.
VERSION = "0.1.0"
UPLOAD_TEMP_PREFIX = "personal-copilot-upload-"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_WORKSPACE = (PROJECT_ROOT / "workspace").resolve()
WATCHER_PROJECT_SOURCE_DETAIL = (
    "Watcher can only monitor uploaded document folders or workspace/."
)


def _is_relative_to(path: Path, parent: Path) -> bool:
    """Return whether ``path`` sits under ``parent`` across Python versions."""
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _watcher_folder_allowed(folder_path: Path) -> bool:
    """Keep file watching focused on user documents, not app source files.

    External absolute paths are valid because a user may keep documents
    outside this repo. Paths inside the repo are only valid when they sit
    under the gitignored ``workspace/`` folder that AGENTS.md reserves for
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


def _require_google_drive_enabled() -> None:
    """Reject Drive routes until the project has a real OAuth app to use."""
    if not settings.google_drive_enabled:
        raise HTTPException(
            status_code=404,
            detail="Google Drive integration is disabled",
        )


async def _cleanup_orphan_upload_dirs() -> None:
    """Remove temp upload folders left behind by interrupted server processes."""
    temp_root = Path(tempfile.gettempdir())
    for path in temp_root.glob(f"{UPLOAD_TEMP_PREFIX}*"):
        if path.is_dir():
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan: run DB bootstrap and own shared async resources.

    Doing this in the lifespan (not at import) lets the test suite spin
    up the app without forcing every test to wait for Postgres. The HTTP
    client and DB engine are closed on shutdown so reloads and tests do
    not leak sockets.
    """
    await _cleanup_orphan_upload_dirs()
    try:
        await init_db()
    except Exception as exc:
        logger.error("Database initialization failed on startup: %s", exc)
    app.state.http_client = httpx.AsyncClient(timeout=2)
    try:
        yield
    finally:
        await app.state.http_client.aclose()
        await engine.dispose()


app = FastAPI(title="Personal Copilot API", version=VERSION, lifespan=lifespan)

# CORS for the configured frontend origins. Defaults cover the Vite dev
# server, while Phase 4 deployments can set ``CORS_ORIGINS``.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def _ollama_healthy(client: httpx.AsyncClient) -> bool:
    """Probe the Ollama HTTP root with a 2-second timeout.

    Returns ``True`` only on a 200; any error (timeout, connection
    refused, non-200) becomes ``False``. The bare ``except`` is
    intentional — anything that goes wrong while probing means "not
    healthy", and we don't want to leak details to the public endpoint.
    """
    try:
        resp = await client.get(settings.ollama_base_url)
        return resp.status_code == 200
    except Exception:
        return False


async def _db_healthy() -> bool:
    """``SELECT 1`` against the async engine.

    Returns ``True`` only if the query round-trips; everything else
    (asyncpg connection failures, auth errors, missing database, …)
    becomes ``False``. Same rationale as :func:`_ollama_healthy` for
    the bare except.
    """
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@app.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    """Liveness + dependency probe.

    Always returns 200 if the API process is up — the bools in the body
    convey the actual state of each dependency. The frontend polls this
    every 30 s to drive the health dot in the sidebar.
    """
    http_client = getattr(request.app.state, "http_client", None)
    if http_client is None:
        # Some tests call the app without entering lifespan. Production requests
        # use the shared client above; this fallback keeps the endpoint robust.
        async with httpx.AsyncClient(timeout=2) as transient_client:
            ollama = await _ollama_healthy(transient_client)
    else:
        ollama = await _ollama_healthy(http_client)

    return HealthResponse(
        status="ok",
        version=VERSION,
        ollama=ollama,
        db=await _db_healthy(),
    )


@app.get(
    "/google-drive/auth/url",
    response_model=GoogleDriveAuthUrlResponse,
)
async def google_drive_auth_url(
    response: Response,
) -> GoogleDriveAuthUrlResponse:
    """Return the Google Drive OAuth browser URL.

    The endpoint does not redirect automatically. The frontend can show
    or open the URL while keeping the backend responsible for OAuth
    config validation.
    """
    _require_google_drive_enabled()
    try:
        oauth_state = secrets.token_urlsafe(32)
        authorization_url = GoogleDriveAuthService().build_authorization_url(
            state=oauth_state
        )
    except GoogleDriveAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response.set_cookie(
        "google_drive_auth_state",
        oauth_state,
        httponly=True,
        samesite="lax",
    )
    return GoogleDriveAuthUrlResponse(authorization_url=authorization_url)


@app.get(
    "/google-drive/auth/callback",
    response_model=GoogleDriveAuthCallbackResponse,
)
async def google_drive_auth_callback(
    request: Request,
    response: Response,
    code: str,
    state: str | None = None,
) -> GoogleDriveAuthCallbackResponse:
    """Exchange Google's OAuth callback code and save the local token JSON."""
    _require_google_drive_enabled()
    expected_state = request.cookies.get("google_drive_auth_state")
    if not state or not expected_state or state != expected_state:
        raise HTTPException(
            status_code=400,
            detail="Invalid Google Drive OAuth state",
        )
    response.delete_cookie("google_drive_auth_state")
    google_drive_auth = GoogleDriveAuthService()
    try:
        await _exchange_google_drive_auth_code(
            google_drive_auth=google_drive_auth,
            request=request,
            code=code,
        )
    except GoogleDriveAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.error("Google Drive token exchange failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="Google Drive token exchange failed",
        ) from exc
    return GoogleDriveAuthCallbackResponse(
        status="authenticated",
        token_saved=google_drive_auth.has_token(),
        token_path=str(google_drive_auth.google_drive_token_path),
    )


@app.get(
    "/google-drive/status",
    response_model=GoogleDriveStatusResponse,
)
async def google_drive_status() -> GoogleDriveStatusResponse:
    """Return whether a persisted Drive token currently exists locally."""
    _require_google_drive_enabled()
    google_drive_auth = GoogleDriveAuthService()
    return GoogleDriveStatusResponse(
        connected=google_drive_auth.has_token(),
        token_path=str(google_drive_auth.google_drive_token_path),
    )


async def _exchange_google_drive_auth_code(
    google_drive_auth: GoogleDriveAuthService,
    request: Request,
    code: str,
) -> None:
    """Exchange a callback code with a shared or short-lived HTTP client."""
    http_client = getattr(request.app.state, "http_client", None)
    if http_client is not None:
        await google_drive_auth.exchange_code_for_token(
            code=code,
            http_client=http_client,
        )
        return
    async with httpx.AsyncClient(timeout=10) as transient_client:
        await google_drive_auth.exchange_code_for_token(
            code=code,
            http_client=transient_client,
        )


# Process-local ingestion state. Phase 2 is single-process and single-user, so
# a lightweight in-memory store is enough. The lock keeps concurrent status
# reads and background-task writes from observing half-updated dictionaries.
class _IngestStatusStore:
    """Thread-safe in-memory status holder for the active ingest job."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._status = self._new_status(state="idle")

    @staticmethod
    def _new_status(state: str, folder_label: str | None = None) -> dict:
        """Build a fresh status payload matching the `/ingest/status` contract."""
        return {
            "state": state,
            "progress": 0,
            "folder_label": folder_label,
            "documents": 0,
            "documents_done": 0,
            "chunks": 0,
            "files": [],
            "error": None,
        }

    def reset_running(self, folder_label: str | None = None) -> None:
        """Start a new ingest job and clear artifacts from the previous one."""
        with self._lock:
            self._status = self._new_status(state="running", folder_label=folder_label)

    def start_running(self, folder_label: str | None = None) -> bool:
        """Start a job only if no other ingest is currently running."""
        with self._lock:
            if self._status["state"] == "running":
                return False
            self._status = self._new_status(state="running", folder_label=folder_label)
            return True

    def set_initial_files(self, files: list[dict]) -> None:
        """Record upload files that were rejected before ingestion started."""
        with self._lock:
            self._status["files"] = deepcopy(files)

    def mark_scanned(self, total: int) -> None:
        """Record the file count discovered by the connector scan step."""
        with self._lock:
            self._status["documents"] = total
            self._status["progress"] = 5

    def mark_progress(self, done: int, total: int) -> None:
        """Move the progress bar through the embedding phase."""
        with self._lock:
            self._status["documents_done"] = done
            self._status["documents"] = total
            if total > 0:
                self._status["progress"] = 5 + int((done / total) * 90)

    def complete(self, result: dict) -> None:
        """Store final service counts for a normal folder ingest."""
        with self._lock:
            self._status.update(
                state="done",
                progress=100,
                documents=result["documents"],
                documents_done=result["documents"],
                chunks=result["chunks"],
                files=deepcopy(result.get("files", [])),
                error=None,
            )

    def complete_uploaded(self, files: list[dict]) -> None:
        """Store final counts for an uploaded folder ingest."""
        failed = [item for item in files if item["status"] == "failed"]
        with self._lock:
            self._status.update(
                state="done" if not failed else "error",
                progress=100,
                documents=sum(1 for item in files if item["status"] == "ingested"),
                documents_done=len(files),
                chunks=sum(item["chunks"] for item in files),
                files=deepcopy(files),
                error=None
                if not failed
                else f"{len(failed)} file(s) could not be ingested",
            )

    def fail(self, error: str) -> None:
        """Surface a background-task failure on the polling endpoint."""
        with self._lock:
            self._status["state"] = "error"
            self._status["error"] = error

    def snapshot(self) -> dict:
        """Return an isolated copy safe for FastAPI to serialize."""
        with self._lock:
            return deepcopy(self._status)


_ingest_status = _IngestStatusStore()


def _reset_ingest_status(folder_label: str | None = None) -> None:
    """Zero the status store and flip ``state`` to ``"running"``.

    Called at the start of every ingest job so a previous job's totals
    don't bleed into the new one's progress bar.
    """
    _ingest_status.reset_running(folder_label)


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
    # 5% pre-scan + up to 90% across the embedding pass = 95% before
    # the DB write. The transactional write at the end flips us
    # straight to 100% via ``_ingest_status.complete`` in ``_run_ingest``.
    _ingest_status.mark_progress(done, total)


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
    log_target: object = req_or_folder
    try:
        watched_folder: str | None = None
        if isinstance(req_or_folder, IngestRequest):
            log_target = req_or_folder.source
            result = await IngestService().ingest_source(
                req_or_folder.source,
                progress=_on_progress,
            )
            if isinstance(req_or_folder.source, LocalSourceConfig):
                watched_folder = req_or_folder.source.folder_path
        else:
            result = await IngestService().ingest_folder(
                req_or_folder,
                source_type or "local",
                progress=_on_progress,
            )
            log_target = req_or_folder
            if (source_type or "local") == "local":
                watched_folder = req_or_folder
        _ingest_status.complete(result)
        if watched_folder is not None:
            _ensure_watcher_for_folder(watched_folder)
        _schedule_wiki_compile()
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
        _schedule_wiki_compile()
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
    effective_size = (
        chunk_size if isinstance(chunk_size, int) else settings.chunk_size
    )
    effective_overlap = (
        chunk_overlap if isinstance(chunk_overlap, int) else settings.chunk_overlap
    )
    return effective_size, effective_overlap


@app.post("/ingest")
async def ingest(req: IngestRequest, background: BackgroundTasks) -> dict:
    """Kick off a re-ingest and return immediately.

    The actual work runs in a ``BackgroundTask`` so the HTTP request
    doesn't block on a multi-minute ingest. The frontend then polls
    ``/ingest/status`` for progress.
    """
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


@app.post("/ingest/upload")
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
    the user can see exactly what was skipped.
    """
    effective_size, effective_overlap = _effective_chunk_settings(
        chunk_size, chunk_overlap
    )
    if effective_overlap >= effective_size:
        raise HTTPException(
            status_code=400,
            detail="chunk_overlap must be smaller than chunk_size",
        )

    if not _ingest_status.start_running(folder_label):
        raise HTTPException(
            status_code=409,
            detail="An ingestion job is already running",
        )
    tmp_root = Path(tempfile.mkdtemp(prefix=UPLOAD_TEMP_PREFIX))
    initial_files: list[dict] = []
    supported_suffixes = {".md", ".pdf"}
    max_upload_bytes = settings.max_upload_file_mb * 1024 * 1024

    try:
        for index, upload in enumerate(files):
            raw_relative = (
                relative_paths[index]
                if index < len(relative_paths)
                else upload.filename or f"file-{index}"
            )
            relative = _safe_relative_path(raw_relative)
            if relative is None:
                initial_files.append(
                    {
                        "file_path": raw_relative,
                        "status": "failed",
                        "chunks": 0,
                        "error": "Unsafe file path",
                    }
                )
                continue
            if relative.suffix.lower() not in supported_suffixes:
                initial_files.append(
                    {
                        "file_path": str(relative),
                        "status": "failed",
                        "chunks": 0,
                        "error": "Unsupported file type",
                    }
                )
                continue
            destination = tmp_root / relative
            await asyncio.to_thread(
                destination.parent.mkdir, parents=True, exist_ok=True
            )
            try:
                await asyncio.to_thread(
                    _save_upload_file, upload, destination, max_upload_bytes
                )
            except ValueError as exc:
                if str(exc) != "file too large":
                    raise
                await asyncio.to_thread(destination.unlink, missing_ok=True)
                initial_files.append(
                    {
                        "file_path": str(relative),
                        "status": "failed",
                        "chunks": 0,
                        "error": (
                            f"File exceeds {settings.max_upload_file_mb} MB limit"
                        ),
                    }
                )
    except Exception:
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


@app.get("/ingest/status")
async def ingest_status() -> dict:
    """Return a snapshot of the current ingest status.

    Returns a deep copy so the caller can't mutate process-local status
    by accident. Frontend polls this every second; cheap because the
    dict is tiny and never touches the database.
    """
    return _ingest_status.snapshot()


_wiki_status: dict = {
    "state": "idle",
    "pages": 0,
    "chunks": 0,
    "last_compiled_at": None,
    "error": None,
}
_wiki_compile_pending = False


async def _raw_documents_from_db() -> list[Document]:
    """Load raw chunk rows as documents for wiki compilation."""
    from sqlalchemy import select

    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(ChunkRecord)
                .where(ChunkRecord.namespace == "raw")
                .order_by(ChunkRecord.file_path, ChunkRecord.chunk_index)
            )
        ).scalars().all()
    return [
        Document(
            page_content=row.content,
            metadata={
                "file_path": row.file_path,
                "source": row.file_path,
                "page_number": row.page_number,
            },
        )
        for row in rows
    ]


async def _run_wiki_compile(*, status_reserved: bool = False) -> None:
    """Compile the wiki unless another task already owns the running state."""
    global _wiki_compile_pending
    if _wiki_status["state"] == "running" and not status_reserved:
        _wiki_compile_pending = True
        logger.info("wiki compilation is already running; queued follow-up")
        return
    while True:
        _wiki_status.update(state="running", error=None)
        try:
            result = await WikiCompiler().compile_and_store(
                await _raw_documents_from_db()
            )
            _wiki_status.update(
                state="done",
                pages=result["pages"],
                chunks=result["chunks"],
                last_compiled_at=datetime.now(timezone.utc).isoformat(),
            )
        except asyncio.CancelledError:
            _wiki_compile_pending = False
            _wiki_status.update(state="idle", error="Cancelled")
            raise
        except Exception as exc:
            _wiki_compile_pending = False
            logger.exception("wiki compile failed")
            _wiki_status["state"] = "error"
            _wiki_status["error"] = str(exc)
            return
        if not _wiki_compile_pending:
            return
        _wiki_compile_pending = False
        logger.info("running queued wiki compilation")


@app.post("/wiki/compile", response_model=WikiCompileResponse)
async def compile_wiki(background: BackgroundTasks) -> WikiCompileResponse:
    """Kick off an immediate wiki compile over indexed raw chunks."""
    if _wiki_status["state"] == "running":
        raise HTTPException(
            status_code=409,
            detail="A wiki compilation job is already running",
        )
    _wiki_status.update(state="running", error=None)
    background.add_task(_run_wiki_compile, status_reserved=True)
    return WikiCompileResponse(status="started")


@app.get("/wiki/status", response_model=WikiStatusResponse)
async def wiki_status() -> WikiStatusResponse:
    """Return current wiki compiler state."""
    return WikiStatusResponse(**_wiki_status)


_watcher: WatcherService | None = None
_watcher_task: asyncio.Task | None = None
_watcher_folder_path: Path | None = None
WATCHER_POLL_SECONDS = 2.0
WIKI_AUTO_COMPILE_DEBOUNCE_SECONDS = 2.0
_wiki_compile_task: asyncio.Task | None = None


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
        _schedule_wiki_compile()
    except Exception:
        logger.exception("watcher failed to process path %s", path)


def _schedule_wiki_compile(
    debounce_seconds: float = WIKI_AUTO_COMPILE_DEBOUNCE_SECONDS,
) -> None:
    """Debounce automatic wiki compiles so rapid edits settle first."""
    global _wiki_compile_task

    async def run_after_delay() -> None:
        try:
            if debounce_seconds > 0:
                await asyncio.sleep(debounce_seconds)
            await _run_wiki_compile()
        except asyncio.CancelledError:
            raise

    if _wiki_compile_task is not None and not _wiki_compile_task.done():
        _wiki_compile_task.cancel()
    _wiki_compile_task = asyncio.create_task(run_after_delay())


def _ensure_watcher_for_folder(folder_path: str | Path) -> None:
    """Start or retarget the watcher after a successful local-folder ingest."""
    global _watcher, _watcher_task, _watcher_folder_path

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
    if _watcher_task is None or _watcher_task.done():
        _watcher_task = asyncio.create_task(_watcher_loop())


async def _watcher_loop() -> None:
    """Poll the configured watcher until it is stopped or cancelled."""
    if _watcher is None:
        return
    try:
        while _watcher.status().state == "running":
            await _watcher.poll_once()
            await asyncio.sleep(WATCHER_POLL_SECONDS)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("watcher polling failed")
        if _watcher is not None:
            _watcher.mark_error(str(exc))


@app.post("/watcher/start", response_model=WatcherStatusResponse)
async def watcher_start() -> WatcherStatusResponse:
    """Start the local watcher polling loop manually."""
    global _watcher, _watcher_task, _watcher_folder_path
    if _watcher is None:
        docs_folder = _require_watchable_folder(Path(settings.docs_folder))
        _watcher = WatcherService(
            folder_path=docs_folder,
            on_change=lambda path: _watcher_ingest(path, docs_folder),
        )
        _watcher_folder_path = docs_folder
    status = _watcher.start()
    if _watcher_task is None or _watcher_task.done():
        _watcher_task = asyncio.create_task(_watcher_loop())
    return WatcherStatusResponse(**status.__dict__)


@app.post("/watcher/stop", response_model=WatcherStatusResponse)
async def watcher_stop() -> WatcherStatusResponse:
    """Stop the local watcher polling loop."""
    global _watcher, _watcher_task, _watcher_folder_path
    if _watcher is None:
        docs_folder = _require_watchable_folder(Path(settings.docs_folder))
        _watcher = WatcherService(
            folder_path=docs_folder,
            on_change=lambda path: _watcher_ingest(path, docs_folder),
        )
        _watcher_folder_path = docs_folder
    status = _watcher.stop()
    if _watcher_task is not None and not _watcher_task.done():
        _watcher_task.cancel()
    return WatcherStatusResponse(**status.__dict__)


@app.get("/watcher/status", response_model=WatcherStatusResponse)
async def watcher_status() -> WatcherStatusResponse:
    """Return current watcher state."""
    if _watcher is None:
        return WatcherStatusResponse(state="idle", folder_path=settings.docs_folder)
    return WatcherStatusResponse(**_watcher.status().__dict__)


@app.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Retrieve top-k chunks, format the prompt, call the LLM.

    If retrieval comes up empty we short-circuit with the refusal
    sentence rather than letting the LLM make something up — the
    grounding rule is enforced *both* by the system prompt AND by this
    early return.
    """
    if "top_k" in req.model_fields_set and "mode" not in req.model_fields_set:
        effective_top_k = req.top_k
    else:
        effective_top_k = MODE_CONFIGS.get(req.mode, MODE_CONFIGS["medium"])["top_k"]

    try:
        return await RagService(
            retriever=RetrievalService(),
            answerer=OllamaAnswerer(chat_model=ChatOllama),
            refusal=REFUSAL,
        ).query(
            req.question,
            top_k=effective_top_k,
            mode=req.mode,
            conversation_context=req.conversation_context,
            artifact_files=req.artifact_files,
        )
    except Exception as exc:
        logger.error("Ollama query pipeline failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "The local AI model service is currently unavailable. "
                "Please ensure Ollama is running."
            ),
        ) from exc


def _build_retrieval_query(req: QueryRequest) -> str:
    """Compatibility wrapper for tests around retrieval query construction."""
    return _rag_retrieval_query(req.question)


def _system_prompt_for_mode(mode: str) -> str:
    """Compatibility wrapper around the Phase 2 answerer system prompt."""
    return _rag_system_prompt_for_mode(mode)


def _merge_current_artifact_results(
    current_results: list[Document],
    global_results: list[Document],
    limit: int,
) -> list[Document]:
    """Compatibility wrapper for current-artifact ranking tests."""
    # RagService owns citation mapping via doc.metadata["file_path"] and
    # doc.metadata["score"].
    return _rag_merge_current_artifact_results(current_results, global_results, limit)
