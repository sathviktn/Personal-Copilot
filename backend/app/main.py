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
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langchain_core.documents import Document
from sqlalchemy import text

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.models.chunk import ChunkRecord
from app.models.schemas import (
    HealthResponse,
    IngestRequest,
    QueryRequest,
    QueryResponse,
    WatcherStatusResponse,
    WikiCompileResponse,
    WikiStatusResponse,
)
from app.services.ingestion import IngestService
from app.services.rag_service import REFUSAL, RagService
from app.services.watcher import WatcherService
from app.services.wiki_compiler import WikiCompiler

logger = logging.getLogger(__name__)

# Surfaced in ``/health`` so the frontend can warn when API and UI fall
# out of sync after a deploy. Bump on every breaking schema change.
VERSION = "0.1.0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan: run DB bootstrap on startup, no-op on shutdown.

    Doing this in the lifespan (not at import) lets the test suite spin
    up the app without forcing every test to wait for Postgres.
    """
    await init_db()
    yield


app = FastAPI(title="Personal Copilot API", version=VERSION, lifespan=lifespan)

# CORS for the Vite dev server. The app is still local-only; a hosted
# deployment will replace this with a settings-driven allow-list.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://localhost:5174",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


async def _ollama_healthy() -> bool:
    """Probe the Ollama HTTP root with a 2-second timeout.

    Returns ``True`` only on a 200; any error (timeout, connection
    refused, non-200) becomes ``False``. The bare ``except`` is
    intentional — anything that goes wrong while probing means "not
    healthy", and we don't want to leak details to the public endpoint.
    """
    try:
        async with httpx.AsyncClient(timeout=2) as client:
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
async def health() -> HealthResponse:
    """Liveness + dependency probe.

    Always returns 200 if the API process is up — the bools in the body
    convey the actual state of each dependency. The frontend polls this
    every 30 s to drive the health dot in the sidebar.
    """
    return HealthResponse(
        status="ok",
        version=VERSION,
        ollama=await _ollama_healthy(),
        db=await _db_healthy(),
    )


# Module-global ingestion status. Single-user local operation lets us
# use one mutable status object; multi-user mode would need per-job IDs.
# The frontend polls ``/ingest/status`` every 1 s while a job is running.
_ingest_status: dict = {
    "state": "idle",
    "progress": 0,
    "documents": 0,
    "documents_done": 0,
    "chunks": 0,
    "error": None,
}


def _reset_ingest_status() -> None:
    """Zero the global status dict and flip ``state`` to ``"running"``.

    Called at the start of every ingest job so a previous job's totals
    don't bleed into the new one's progress bar.
    """
    _ingest_status.update(
        state="running",
        progress=0,
        documents=0,
        documents_done=0,
        chunks=0,
        error=None,
    )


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
        _ingest_status["documents"] = total
        _ingest_status["progress"] = 5
        return
    _ingest_status["documents_done"] = done
    _ingest_status["documents"] = total
    if total > 0:
        # 5% pre-scan + up to 90% across the embedding pass = 95% before
        # the DB write. The transactional write at the end flips us
        # straight to 100% via ``_ingest_status.update(progress=100)``
        # in ``_run_ingest``.
        _ingest_status["progress"] = 5 + int((done / total) * 90)


async def _run_ingest(req: IngestRequest) -> None:
    """Background-task wrapper around :meth:`IngestService.ingest_folder`.

    Maintains the global ``_ingest_status`` dict end-to-end. The wrapper
    is what FastAPI schedules via ``BackgroundTasks``; the actual
    business logic stays in :class:`~app.services.ingestion.IngestService`
    so tests can drive it without an HTTP boundary.
    """
    _reset_ingest_status()
    try:
        result = await IngestService().ingest_source(req.source, progress=_on_progress)
        # Authoritative final counts come from the service return value
        # (the callback only knows about files, not the final chunk
        # total). Setting progress=100 here is what flips the UI to its
        # "done" state.
        _ingest_status.update(
            state="done",
            progress=100,
            documents=result["documents"],
            documents_done=result["documents"],
            chunks=result["chunks"],
        )
    except Exception as exc:
        # Catch-all because this is a background task: an uncaught
        # exception here would vanish into the FastAPI event loop with
        # no way for the user to see what went wrong. We log the
        # traceback AND surface the short ``str(exc)`` on the polling
        # endpoint so the UI can show it inline.
        logger.exception("ingest failed for %s", req.source)
        _ingest_status["state"] = "error"
        _ingest_status["error"] = str(exc)


@app.post("/ingest")
async def ingest(req: IngestRequest, background: BackgroundTasks) -> dict:
    """Kick off a re-ingest and return immediately.

    The actual work runs in a ``BackgroundTask`` so the HTTP request
    doesn't block on a multi-minute ingest. The frontend then polls
    ``/ingest/status`` for progress.
    """
    background.add_task(_run_ingest, req)
    return {"status": "started"}


@app.get("/ingest/status")
async def ingest_status() -> dict:
    """Return a snapshot of the global ingest status.

    Returns a *copy* so the caller can't mutate our module-global by
    accident. Frontend polls this every second; cheap because the dict
    is tiny and never touches the database.
    """
    return dict(_ingest_status)


_wiki_status: dict = {
    "state": "idle",
    "pages": 0,
    "chunks": 0,
    "last_compiled_at": None,
    "error": None,
}


async def _raw_documents_from_db() -> list[Document]:
    """Load raw chunk rows as documents for wiki compilation."""
    from sqlalchemy import select

    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(ChunkRecord).where(ChunkRecord.namespace == "raw")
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


async def _run_wiki_compile() -> None:
    """Background wiki compile task over currently indexed raw chunks."""
    _wiki_status.update(state="running", error=None)
    try:
        result = await WikiCompiler().compile_and_store(await _raw_documents_from_db())
        _wiki_status.update(
            state="done",
            pages=result["pages"],
            chunks=result["chunks"],
            last_compiled_at=datetime.now(timezone.utc).isoformat(),
        )
    except Exception as exc:
        logger.exception("wiki compile failed")
        _wiki_status["state"] = "error"
        _wiki_status["error"] = str(exc)


@app.post("/wiki/compile", response_model=WikiCompileResponse)
async def compile_wiki(background: BackgroundTasks) -> WikiCompileResponse:
    """Kick off a manual LLM Wiki compile over indexed raw chunks."""
    background.add_task(_run_wiki_compile)
    return WikiCompileResponse(status="started")


@app.get("/wiki/status", response_model=WikiStatusResponse)
async def wiki_status() -> WikiStatusResponse:
    """Return current wiki compiler state."""
    return WikiStatusResponse(**_wiki_status)


_watcher: WatcherService | None = None
_watcher_task: asyncio.Task | None = None
WATCHER_POLL_SECONDS = 2.0


async def _watcher_ingest(_: Path) -> None:
    """Re-ingest the configured docs folder after a watcher event."""
    await IngestService().ingest_folder(settings.docs_folder)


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
    except Exception:
        logger.exception("watcher polling failed")


@app.post("/watcher/start", response_model=WatcherStatusResponse)
async def watcher_start() -> WatcherStatusResponse:
    """Start the opt-in local watcher polling loop."""
    global _watcher, _watcher_task
    if _watcher is None:
        _watcher = WatcherService(
            folder_path=Path(settings.docs_folder),
            on_change=_watcher_ingest,
        )
    status = _watcher.start()
    if _watcher_task is None or _watcher_task.done():
        _watcher_task = asyncio.create_task(_watcher_loop())
    return WatcherStatusResponse(**status.__dict__)


@app.post("/watcher/stop", response_model=WatcherStatusResponse)
async def watcher_stop() -> WatcherStatusResponse:
    """Stop the opt-in local watcher polling loop."""
    global _watcher, _watcher_task
    if _watcher is None:
        _watcher = WatcherService(
            folder_path=Path(settings.docs_folder),
            on_change=_watcher_ingest,
        )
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
    return await RagService(refusal=REFUSAL).query(req.question, top_k=req.top_k)
