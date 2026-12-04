"""LLM Wiki compile endpoints and the debounced auto-compile scheduler.

Owns the wiki compiler's process-local state: a :class:`StatusStore`
for the ``/wiki/status`` contract, a queued-follow-up flag so a compile
requested mid-run happens exactly once afterwards, and a
:class:`SingletonTask` implementing the debounce that the watcher and
ingest flows use to auto-refresh the wiki after changes settle — only
when ``WIKI_AUTO_COMPILE_ENABLED`` is set (default off, #7).
"""

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, HTTPException
from langchain_core.documents import Document
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.jobs import SingletonTask, StatusStore
from app.models.chunk import ChunkRecord
from app.models.schemas import WikiCompileResponse, WikiStatusResponse
from app.services.wiki_compiler import WIKI_INDEX_PATH, WikiCompiler

logger = logging.getLogger(__name__)

router = APIRouter()

# Debounce window for automatic compiles: rapid file edits collapse into
# one rebuild that runs after changes have settled for this long.
WIKI_AUTO_COMPILE_DEBOUNCE_SECONDS = 2.0

_wiki_status = StatusStore(
    {
        "state": "idle",
        "pages": 0,
        "chunks": 0,
        "last_compiled_at": None,
        "error": None,
    }
)
# Set when a compile is requested while another is running; the running
# task drains it by looping exactly once more.
_wiki_compile_pending = False
_wiki_compile_task = SingletonTask()


async def _raw_documents_from_db() -> list[Document]:
    """Load raw chunk rows as documents for wiki compilation."""
    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(ChunkRecord)
                    .where(ChunkRecord.namespace == "raw")
                    .order_by(ChunkRecord.file_path, ChunkRecord.chunk_index)
                )
            )
            .scalars()
            .all()
        )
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
            _wiki_status.update(state="error", error=str(exc))
            return
        if not _wiki_compile_pending:
            return
        _wiki_compile_pending = False
        logger.info("running queued wiki compilation")


def _schedule_wiki_compile(
    debounce_seconds: float = WIKI_AUTO_COMPILE_DEBOUNCE_SECONDS,
) -> None:
    """Debounce automatic wiki compiles so rapid edits settle first.

    No-op unless ``settings.wiki_auto_compile_enabled`` is set: auto-compile
    otherwise queues chat prompts (via ``rag_service``'s wiki-first lookup)
    behind a local LLM job every time a file is ingested or changes. Raw
    ingestion itself is untouched by this flag. Use ``POST /wiki/compile``
    for an explicit, on-demand refresh.
    """
    if not settings.wiki_auto_compile_enabled:
        return

    async def run_after_delay() -> None:
        if debounce_seconds > 0:
            await asyncio.sleep(debounce_seconds)
        await _run_wiki_compile()

    _wiki_compile_task.reschedule(run_after_delay)


@router.post("/wiki/compile", response_model=WikiCompileResponse)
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


async def _namespace_freshness() -> dict[str, datetime]:
    """Return the newest ``indexed_at`` per chunk namespace (``raw``/``wiki``).

    Every successful compile rewrites the wiki rows (the index page carries
    a fresh ``updated:`` stamp), so the wiki maximum is the last compile
    time. Deletions do not bump the raw maximum; they are caught by
    :func:`_has_wiki_index` instead (#175).
    """
    async with AsyncSessionLocal() as session:
        rows = await session.execute(
            select(ChunkRecord.namespace, func.max(ChunkRecord.indexed_at))
            .where(ChunkRecord.namespace.in_(("raw", "wiki")))
            .group_by(ChunkRecord.namespace)
        )
        return {namespace: newest for namespace, newest in rows.all()}


async def _has_wiki_index() -> bool:
    """Whether the compiled corpus index exists.

    Removing a document deletes its wiki page *and* the index that still
    lists it (``app.services.reconcile``). A wiki without its index is
    therefore one that has lost a page since the last compile: stale until
    recompiled, which survives a restart because it is read from the table.
    """
    async with AsyncSessionLocal() as session:
        found = await session.execute(
            select(ChunkRecord.id)
            .where(
                ChunkRecord.namespace == "wiki",
                ChunkRecord.file_path == WIKI_INDEX_PATH,
            )
            .limit(1)
        )
        return found.first() is not None


async def _staleness() -> dict:
    """Build the #52 staleness fields; unknown (``None``) if the DB fails."""
    try:
        newest = await _namespace_freshness()
        has_index = await _has_wiki_index()
    except Exception:
        # Status is polled every few seconds; a DB hiccup must not break it.
        logger.warning("could not read wiki staleness", exc_info=True)
        return {"stale": None}
    raw, wiki_at = newest.get("raw"), newest.get("wiki")
    return {
        "stale": raw is not None
        and (wiki_at is None or raw > wiki_at or not has_index),
        "raw_updated_at": raw,
        "wiki_updated_at": wiki_at,
    }


@router.get("/wiki/status", response_model=WikiStatusResponse)
async def wiki_status() -> WikiStatusResponse:
    """Return current wiki compiler state plus raw-vs-wiki staleness."""
    return WikiStatusResponse(**_wiki_status.snapshot(), **await _staleness())
