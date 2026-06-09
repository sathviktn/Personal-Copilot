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

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import BackgroundTasks, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from sqlalchemy import text

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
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

# System prompt for the RAG chain. ``/no_think`` is a qwen3-specific
# directive that suppresses its reasoning trace; if/when the LLM is
# swapped, this prefix needs to be revisited along with the rest of the
# prompt.
SYSTEM_PROMPT = (
    "/no_think\n"
    "You are a personal knowledge assistant for the user.\n"
    "Answer using ONLY the provided context. Do not use outside knowledge.\n"
    "If the answer is not in the context, respond with EXACTLY this sentence "
    "and nothing else:\n"
    f'"{REFUSAL}"'
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan: run DB bootstrap on startup, no-op on shutdown.

    Doing this in the lifespan (not at import) lets the test suite spin
    up the app without forcing every test to wait for Postgres.
    """
    await init_db()
    yield


app = FastAPI(title="Personal Copilot API", version=VERSION, lifespan=lifespan)

# CORS for the Vite dev server. Phase 1 is local-only; Phase 4 swaps
# this for an allow-list driven by ``settings``.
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


# Module-global ingestion status. Single-user Phase 1 lets us get away
# with a mutable global; Phase 2's multi-user mode (if it ever comes)
# will need a per-job ID keyed dict. The frontend polls
# ``/ingest/status`` every 1 s while a job is running.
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


async def _run_ingest(folder_path: str, source_type: str) -> None:
    """Background-task wrapper around :meth:`IngestService.ingest_folder`.

    Maintains the global ``_ingest_status`` dict end-to-end. The wrapper
    is what FastAPI schedules via ``BackgroundTasks``; the actual
    business logic stays in :class:`~app.services.ingestion.IngestService`
    so tests can drive it without an HTTP boundary.
    """
    _reset_ingest_status()
    try:
        result = await IngestService().ingest_folder(
            folder_path, source_type, progress=_on_progress
        )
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
        logger.exception("ingest_folder failed for %s", folder_path)
        _ingest_status["state"] = "error"
        _ingest_status["error"] = str(exc)


@app.post("/ingest")
async def ingest(req: IngestRequest, background: BackgroundTasks) -> dict:
    """Kick off a re-ingest and return immediately.

    The actual work runs in a ``BackgroundTask`` so the HTTP request
    doesn't block on a multi-minute ingest. The frontend then polls
    ``/ingest/status`` for progress.
    """
    background.add_task(_run_ingest, req.folder_path, req.source_type)
    return {"status": "started"}


@app.get("/ingest/status")
async def ingest_status() -> dict:
    """Return a snapshot of the global ingest status.

    Returns a *copy* so the caller can't mutate our module-global by
    accident. Frontend polls this every second; cheap because the dict
    is tiny and never touches the database.
    """
    return dict(_ingest_status)


@app.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Retrieve top-k chunks, format the prompt, call the LLM.

    If retrieval comes up empty we short-circuit with the refusal
    sentence rather than letting the LLM make something up — the
    grounding rule is enforced *both* by the system prompt AND by this
    early return.
    """
    results = await RetrievalService().retrieve(req.question, top_k=req.top_k)

    # Zero-results path: the LLM never sees this question. Cheaper, and
    # removes one whole class of "model decided to hallucinate" failure.
    if not results:
        return QueryResponse(answer=REFUSAL, sources=[])

    # Numbered context blocks. The "[N]" prefix gives the LLM a stable
    # way to cite back into the context if we ever want to extract
    # span-level citations (Phase 3 work — currently unused).
    context_blocks = [
        f"[{i}] (source: {doc.metadata.get('file_path', 'unknown')})\n"
        f"{doc.page_content}"
        for i, doc in enumerate(results, 1)
    ]
    context = "\n\n".join(context_blocks)
    user_prompt = f"Context:\n{context}\n\nQuestion: {req.question}"

    # ``temperature=0`` is critical for grounded RAG — every degree of
    # creativity is a degree closer to fabrication. Don't ship a tunable
    # for this; lock it.
    llm = ChatOllama(
        model=settings.llm_model,
        base_url=settings.ollama_base_url,
        temperature=0,
    )
    response = await llm.ainvoke(
        [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_prompt)]
    )
    answer = str(response.content).strip()

    sources = [
        QuerySource(file_path=doc.metadata.get("file_path", "unknown"))
        for doc in results
    ]
    return QueryResponse(answer=answer, sources=sources)
