"""Personal Copilot FastAPI entrypoint.

Wires the three Phase 1 endpoints — ``/health``, ``/ingest``,
``/query`` — and the polling companion ``/ingest/status``. The app's
lifespan handler runs :func:`~app.core.database.init_db` on startup so
that pgvector is installed and tables exist before the first request.

The strict-grounding system prompt is defined here as a module constant
rather than living in its own file because (a) Phase 1's whole RAG
"chain" is a dozen lines and (b) the refusal sentence is the
load-bearing piece of the project's no-hallucination guarantee — keeping
it next to the route that uses it makes that contract obvious.
"""

import asyncio
import logging
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from copy import deepcopy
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
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from sqlalchemy import text

from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine, init_db
from app.models.schemas import (
    HealthResponse,
    IngestRequest,
    QueryRequest,
    QueryResponse,
    QuerySource,
)
from app.services.ingestion import IngestService
from app.services.retrieval import RetrievalService

logger = logging.getLogger(__name__)

# Surfaced in ``/health`` so the frontend can warn when API and UI fall
# out of sync after a deploy. Bump on every breaking schema change.
VERSION = "0.1.0"

# The exact sentence the LLM must emit when retrieval comes up empty or
# the retrieved context doesn't contain the answer. Tested verbatim in
# ``test_api.py::test_query_refuses_off_topic``; do not edit casually.
REFUSAL = "I don't have that information in your documents."

# Per-mode retrieval and generation parameters.
#
# top_k    — how many chunks to pull from pgvector
# num_ctx  — Ollama context window (tokens); larger = slower but sees more
# style    — appended to the system prompt to guide answer depth/format
#
# "fast" is tuned for snappy answers (like a chat app); "high" uses the
# bulk of qwen3:14b's context window and asks for structured, exhaustive
# responses. "medium" is the everyday default.
_MODE_CONFIGS: dict[str, dict] = {
    "fast": {
        "top_k": 5,
        "num_ctx": 4096,
        "style": "Be brief and direct. Answer in 1–3 sentences maximum.",
    },
    "medium": {
        "top_k": 10,
        "num_ctx": 8192,
        "style": "",
    },
    "high": {
        "top_k": 20,
        "num_ctx": 32768,
        "style": (
            "Be comprehensive and thorough. Use markdown headers and bullet points "
            "where appropriate. Cover every relevant aspect found in the context."
        ),
    },
}

_BASE_SYSTEM_PROMPT = (
    "/no_think\n"
    "You are a personal knowledge assistant for the user.\n"
    "Answer using ONLY the provided context. Do not use outside knowledge.\n"
    "If the answer is not in the context, respond with EXACTLY this sentence "
    "and nothing else:\n"
    f'"{REFUSAL}"'
)


def _system_prompt_for_mode(mode: str) -> str:
    """Return the system prompt with the mode's answer-style instruction appended.

    ``/no_think`` is a qwen3-specific directive that suppresses its reasoning
    trace; if/when the LLM is swapped this prefix needs revisiting.
    """
    style = _MODE_CONFIGS.get(mode, _MODE_CONFIGS["medium"])["style"]
    if style:
        return f"{_BASE_SYSTEM_PROMPT}\n{style}"
    return _BASE_SYSTEM_PROMPT


# Keep the module-level constant for the refusal test which imports it directly.
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT

GREETING_RESPONSE = "Hi, how can I help you?"
GREETING_INPUTS = {
    "hi",
    "hi there",
    "hello",
    "hey",
    "hey there",
    "good morning",
    "good afternoon",
    "good evening",
}
CURRENT_ARTIFACT_PRIORITY_MARGIN = 0.05
UPLOAD_TEMP_PREFIX = "personal-copilot-upload-"


def _is_small_talk(question: str) -> bool:
    """Return true for simple greetings that should not pay the RAG/LLM cost."""
    normalized = question.strip().lower().rstrip("!.?")
    return normalized in GREETING_INPUTS


def _build_retrieval_query(req: QueryRequest) -> str:
    """Return the embedding query without metadata or chat-history dilution.

    Current-chat artifact filenames are used later as metadata filters,
    not appended to the text sent to the embedding model.
    """
    return req.question


def _clean_artifact_files(artifact_files: list[str]) -> list[str]:
    """Return non-empty artifact paths in original order without duplicates."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for file_path in artifact_files:
        stripped = file_path.strip()
        normalized = _normalize_file_path(stripped)
        if not stripped or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(stripped)
    return cleaned


def _normalize_file_path(file_path: str) -> str:
    """Normalize paths for current-artifact matching across OS separators."""
    return file_path.replace("\\", "/").strip().lower().strip("/")


def _candidate_top_k(effective_top_k: int, req: QueryRequest) -> int:
    """Fetch extra candidates when hints exist so artifact chunks can surface."""
    if not _clean_artifact_files(req.artifact_files):
        return effective_top_k
    return min(50, max(effective_top_k, effective_top_k * 3))


def _merge_current_artifact_results(
    current_results: list[Document],
    global_results: list[Document],
    limit: int,
) -> list[Document]:
    """Return strong current-chat artifact chunks first, then best fallback chunks."""
    candidates: list[tuple[Document, bool]] = []
    seen: set[tuple[str, int | None, int | None]] = set()
    for doc, is_current in [
        *((doc, True) for doc in current_results),
        *((doc, False) for doc in global_results),
    ]:
        key = (
            doc.metadata["file_path"],
            doc.metadata.get("page_number"),
            doc.metadata.get("chunk_index"),
        )
        if key in seen:
            continue
        seen.add(key)
        candidates.append((doc, is_current))

    best_score = max(
        (float(doc.metadata.get("score") or 0.0) for doc, _ in candidates),
        default=0.0,
    )
    candidates.sort(
        key=lambda item: (
            0
            if item[1]
            and float(item[0].metadata.get("score") or 0.0)
            >= best_score - CURRENT_ARTIFACT_PRIORITY_MARGIN
            else 1,
            -float(item[0].metadata.get("score") or 0.0),
        )
    )
    return [doc for doc, _ in candidates[:limit]]


def _conversation_context_prompt(req: QueryRequest) -> str:
    """Return recent chat context for reference resolution, not grounding."""
    context = (req.conversation_context or "").strip()
    if not context:
        return ""
    return (
        "Conversation context (not authoritative; use only to resolve references):\n"
        f"{context}\n\n"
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


# Process-local ingestion state. Phase 1 is single-process and single-user, so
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


async def _run_ingest(folder_path: str, source_type: str) -> None:
    """Background-task wrapper around :meth:`IngestService.ingest_folder`.

    Maintains the process-local status store end-to-end. The wrapper is
    what FastAPI schedules via ``BackgroundTasks``; the actual business
    logic stays in :class:`~app.services.ingestion.IngestService` so
    tests can drive it without an HTTP boundary.
    """
    try:
        result = await IngestService().ingest_folder(
            folder_path, source_type, progress=_on_progress
        )
        # Authoritative final counts come from the service return value
        # (the callback only knows about files, not the final chunk
        # total). Setting progress=100 here is what flips the UI to its
        # "done" state.
        _ingest_status.complete(result)
    except Exception as exc:
        # Catch-all because this is a background task: an uncaught
        # exception here would vanish into the FastAPI event loop with
        # no way for the user to see what went wrong. We log the
        # traceback AND surface the short ``str(exc)`` on the polling
        # endpoint so the UI can show it inline.
        logger.exception("ingest_folder failed for %s", folder_path)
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
    if not _ingest_status.start_running(req.folder_path):
        raise HTTPException(
            status_code=409,
            detail="An ingestion job is already running",
        )
    background.add_task(_run_ingest, req.folder_path, req.source_type)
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


@app.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Retrieve top-k chunks, format the prompt, call the LLM.

    If retrieval comes up empty we short-circuit with the refusal
    sentence rather than letting the LLM make something up — the
    grounding rule is enforced *both* by the system prompt AND by this
    early return.
    """
    if _is_small_talk(req.question):
        return QueryResponse(answer=GREETING_RESPONSE, sources=[])

    mode_cfg = _MODE_CONFIGS.get(req.mode, _MODE_CONFIGS["medium"])
    # Mode drives top_k for the current UI, while legacy callers can
    # still pass top_k alone without sending mode.
    if "top_k" in req.model_fields_set and "mode" not in req.model_fields_set:
        effective_top_k = req.top_k
    else:
        effective_top_k = mode_cfg["top_k"]

    started_at = time.perf_counter()
    retrieval_query = _build_retrieval_query(req)
    candidate_top_k = _candidate_top_k(effective_top_k, req)
    artifact_files = _clean_artifact_files(req.artifact_files)
    retriever = RetrievalService()
    try:
        if artifact_files:
            current_results, global_results = await asyncio.gather(
                retriever.retrieve(
                    retrieval_query,
                    top_k=effective_top_k,
                    file_paths=artifact_files,
                ),
                retriever.retrieve(retrieval_query, top_k=candidate_top_k),
            )
            results = _merge_current_artifact_results(
                current_results, global_results, limit=effective_top_k
            )
        else:
            results = await retriever.retrieve(
                retrieval_query, top_k=candidate_top_k
            )
    except Exception as exc:
        logger.error("Ollama embedding retrieval failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "The local AI model service is currently unavailable. "
                "Please ensure Ollama is running."
            ),
        ) from exc
    retrieval_ms = int((time.perf_counter() - started_at) * 1000)
    logger.info(
        "query mode=%s top_k=%s candidate_top_k=%s retrieval=%sms results=%s scores=%s",
        req.mode,
        effective_top_k,
        candidate_top_k,
        retrieval_ms,
        len(results),
        [
            {
                "file": doc.metadata["file_path"],
                "score": round(doc.metadata["score"], 3),
            }
            for doc in results
        ],
    )

    # Zero-results path: the LLM never sees this question. Cheaper, and
    # removes one whole class of "model decided to hallucinate" failure.
    if not results:
        return QueryResponse(answer=REFUSAL, sources=[])

    # Numbered context blocks. The "[N]" prefix gives the LLM a stable
    # way to cite back into the context if we ever want to extract
    # span-level citations (Phase 3 work — currently unused).
    context_blocks = [
        f"[{i}] (source: {doc.metadata['file_path']})\n"
        f"{doc.page_content}"
        for i, doc in enumerate(results, 1)
    ]
    context = "\n\n".join(context_blocks)
    conversation_context = _conversation_context_prompt(req)
    user_prompt = (
        f"Context:\n{context}\n\n"
        f"{conversation_context}"
        f"Question: {req.question}"
    )

    # ``temperature=0`` is critical for grounded RAG — every degree of
    # creativity is a degree closer to fabrication. Don't ship a tunable
    # for this; lock it.
    # ``num_ctx`` scales with mode: fast=4k, medium=8k, high=32k.
    llm = ChatOllama(
        model=settings.llm_model,
        base_url=settings.ollama_base_url,
        temperature=0,
        num_ctx=mode_cfg["num_ctx"],
    )
    llm_started_at = time.perf_counter()
    try:
        response = await llm.ainvoke(
            [
                SystemMessage(content=_system_prompt_for_mode(req.mode)),
                HumanMessage(content=user_prompt),
            ]
        )
    except Exception as exc:
        logger.error("Ollama invocation failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "The local AI model service is currently unavailable. "
                "Please ensure Ollama is running."
            ),
        ) from exc
    llm_ms = int((time.perf_counter() - llm_started_at) * 1000)
    logger.info(
        "query llm completed in %sms using model=%s", llm_ms, settings.llm_model
    )
    answer = str(response.content).strip()

    sources = [
        QuerySource(
            file_path=doc.metadata["file_path"],
            page_number=doc.metadata.get("page_number"),
            chunk_index=doc.metadata.get("chunk_index"),
            score=doc.metadata.get("score"),
        )
        for doc in results
    ]
    return QueryResponse(answer=answer, sources=sources)
