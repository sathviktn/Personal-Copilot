"""System/admin API (#161): inspect, clear and reset, for testing and operations.

The normal API does what the UI does, one item at a time. This router adds
the system-level actions a tester or an agent needs and a user should never
trigger by accident: see what is indexed, clear one kind of data, or return
the install to empty. In the frontend only the owner's admin page calls it,
from one module (``src/api/admin.ts``; a test enforces that), with a token
the owner types into the page (#185).

Access is two locks, checked in this order by :func:`require_admin`, which
every route inherits through the router's ``dependencies``:

1. **Availability → 404.** The API exists only when ``ADMIN_API_ENABLED`` is
   true *and* ``ADMIN_API_TOKEN`` has at least :data:`ADMIN_TOKEN_MIN_LENGTH`
   characters. Otherwise every route answers 404, the same "this feature is
   not here" answer Gmail and Drive give, so a default install has no admin
   surface and a weak token cannot be used at all.
2. **Token → 401.** The ``X-Admin-Token`` header must equal the configured
   token, compared in constant time. Missing and wrong get the same body.

Why a token on a server bound to 127.0.0.1: a web page open in the user's
browser can send requests to localhost (see docs/security.md, #98/#99). A
custom header a page cannot guess is what stops it resetting the install.
The token is never logged and never returned (``/admin/config`` masks it).

Destructive routes return what they removed. The SQL lives in
:mod:`app.services.admin_data`; this module also resets the in-memory job
status that would otherwise keep describing data that no longer exists.
"""

import hmac
import logging
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Security
from fastapi.security import APIKeyHeader

from app.api import gmail, ingest, sources, watcher, wiki
from app.core.config import settings
from app.models.schemas import (
    AdminChunk,
    AdminChunksResponse,
    AdminClearConversationsResponse,
    AdminClearIndexResponse,
    AdminClearRemindersResponse,
    AdminConversationDetail,
    AdminConversationsResponse,
    AdminConversationSummary,
    AdminFilesResponse,
    AdminIndexedFile,
    AdminResetResponse,
    AdminStatsResponse,
    AdminTrace,
    AdminTracesResponse,
    AdminTraceSummary,
)
from app.services import admin_data

logger = logging.getLogger(__name__)

#: Shorter tokens keep the admin API hidden rather than weakly protected.
ADMIN_TOKEN_MIN_LENGTH = 24
ADMIN_TOKEN_HEADER = "X-Admin-Token"
#: Mask shown in place of any credential-like setting.
REDACTED = "***"
#: Upper bound for ``GET /admin/chunks``; chunk text can be large.
MAX_CHUNKS_PER_PAGE = 500
#: Upper bound for ``GET /admin/traces``.
MAX_TRACES_PER_PAGE = 500
#: Upper bound for ``GET /admin/conversations``.
MAX_CONVERSATIONS_PER_PAGE = 500

_admin_token_header = APIKeyHeader(
    name=ADMIN_TOKEN_HEADER,
    scheme_name="AdminToken",
    description=(
        "System token for /admin/* (the ADMIN_API_TOKEN setting). The admin "
        "API is off unless ADMIN_API_ENABLED=true."
    ),
    # We raise our own errors so "disabled" (404) is decided before "wrong
    # token" (401); auto_error would answer 403 for a missing header first.
    auto_error=False,
)


def admin_api_available() -> bool:
    """Whether the admin API is switched on with a usable token."""
    return (
        settings.admin_api_enabled
        and len(settings.admin_api_token) >= ADMIN_TOKEN_MIN_LENGTH
    )


def warn_if_misconfigured() -> None:
    """Log once at startup when the API was enabled but cannot be opened."""
    if settings.admin_api_enabled and not admin_api_available():
        logger.warning(
            "ADMIN_API_ENABLED is true but ADMIN_API_TOKEN is shorter than %d "
            "characters; /admin/* stays disabled",
            ADMIN_TOKEN_MIN_LENGTH,
        )


async def require_admin(
    provided: str | None = Security(_admin_token_header),
) -> None:
    """Gate every admin route: 404 when unavailable, 401 on a bad token."""
    if not admin_api_available():
        raise HTTPException(status_code=404, detail="Not Found")
    expected = settings.admin_api_token.encode()
    # compare_digest takes the same time wherever the first mismatch is, so
    # response timing cannot be used to guess the token byte by byte.
    if provided is None or not hmac.compare_digest(provided.encode(), expected):
        raise HTTPException(status_code=401, detail="Invalid admin token")


router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


def _job_states() -> dict[str, str]:
    """Current state of the background jobs, read from their status stores."""
    current = watcher._watcher
    return {
        "ingest": str(ingest._ingest_status["state"]),
        "wiki": str(wiki._wiki_status["state"]),
        "watcher": current.status().state if current is not None else "idle",
    }


#: Jobs that write chunks (ingest, wiki compile) or chunks and sources
#: (source sync): clearing the index under one would leave half-written rows.
INDEX_WRITERS = ("ingest", "wiki", "source sync")
#: The one job that writes bill facts, reminders and the sync cursor.
REMINDER_WRITERS = ("Gmail sync",)
#: Reset clears every table, so every writer conflicts with it.
ALL_WRITERS = INDEX_WRITERS + REMINDER_WRITERS


def _gmail_syncing() -> bool:
    """Whether a Gmail sync (poll-loop run or manual) is writing right now.

    Reads the existing service without creating one, so an install with
    Gmail off never builds a sync service just to answer this.
    """
    service = gmail._sync_service
    if service is not None and service.is_syncing:
        return True
    return gmail._manual_task.is_running()


def _running_jobs() -> list[str]:
    """Names of jobs that are writing data right now."""
    states = _job_states()
    running = [name for name in ("ingest", "wiki") if states[name] == "running"]
    # "watching": the folder watcher is writing one of the source's files (#260).
    writing = {"running", watcher.WATCHING}
    if any(store["state"] in writing for store in sources._source_progress.values()):
        running.append("source sync")
    if _gmail_syncing():
        running.append("Gmail sync")
    return running


def _refuse_while_writing(action: str, conflicts: tuple[str, ...]) -> None:
    """Answer 409 if a job that writes what ``action`` deletes is running (#230).

    One check for every destructive route, so they all word it alike:
    ``Cannot <action> while a job is running: <jobs>``.
    """
    running = [job for job in _running_jobs() if job in conflicts]
    if running:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot {action} while a job is running: {', '.join(running)}",
        )


def _redact_dsn(dsn: str) -> str:
    """Keep a DSN's host and database, mask its password."""
    parts = urlsplit(dsn)
    if not parts.password:
        return dsn
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit(parts._replace(netloc=f"{parts.username}:{REDACTED}@{host}"))


def _redact(key: str, value: Any) -> Any:
    """Mask credential-like settings; everything else passes through."""
    if key.endswith("_dsn") and isinstance(value, str):
        return _redact_dsn(value)
    # ``*_token_path`` is a file location, not a credential, so it ends in
    # ``_path`` and is left readable; the token and secret values are not.
    if key.endswith(("_secret", "_token", "_password")):
        return REDACTED if value else ""
    return value


@router.get("/stats", response_model=AdminStatsResponse, summary="Count everything")
async def admin_stats() -> AdminStatsResponse:
    """Row counts per table and chunk namespace, plus live job states.

    Answers "what is in this install right now?" in one call: chats,
    messages, sources, indexed files and chunks (``raw`` vs ``wiki``), bill
    facts, reminders, and whether ingest, wiki compile or the watcher is busy.
    """
    stats = await admin_data.collect_stats()
    return AdminStatsResponse(**stats, jobs=_job_states())


@router.get("/config", summary="Show effective settings")
async def admin_config() -> dict[str, Any]:
    """The settings the server is actually running with, credentials masked.

    Useful for "why is it behaving like this?": shows values after the env
    file, environment and defaults are merged. Secrets, tokens and the
    database password are replaced by ``***``.
    """
    dumped = settings.model_dump(mode="json")
    return {key: _redact(key, value) for key, value in sorted(dumped.items())}


@router.get("/files", response_model=AdminFilesResponse, summary="List indexed files")
async def admin_files(
    namespace: Literal["raw", "wiki"] | None = Query(
        default=None, description="Only this namespace; omit for both."
    ),
) -> AdminFilesResponse:
    """Every searchable file and compiled wiki page, with its chunk count."""
    files = await admin_data.list_files(namespace)
    return AdminFilesResponse(files=[AdminIndexedFile(**item) for item in files])


@router.get(
    "/chunks", response_model=AdminChunksResponse, summary="Read indexed chunks"
)
async def admin_chunks(
    file_path: str | None = Query(
        default=None, description="Exact indexed path, e.g. notes/a.md."
    ),
    namespace: Literal["raw", "wiki"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=MAX_CHUNKS_PER_PAGE),
) -> AdminChunksResponse:
    """The text that was indexed, in reading order; embeddings are never sent.

    Filter by ``file_path`` to read one document as the retriever sees it,
    or by ``namespace=wiki`` plus a ``wiki/...`` path to read a compiled page.
    """
    chunks = await admin_data.list_chunks(file_path, namespace, limit)
    return AdminChunksResponse(chunks=[AdminChunk(**item) for item in chunks])


@router.get("/traces", response_model=AdminTracesResponse, summary="List answer traces")
async def admin_traces(
    limit: int = Query(default=50, ge=1, le=MAX_TRACES_PER_PAGE),
    conversation_id: UUID | None = Query(
        default=None, description="Only traces linked to this conversation."
    ),
) -> AdminTracesResponse:
    """Recent answers, newest first: outcome, answering tier and latency (#184).

    One row per question asked through ``/query`` or ``/query/stream``. A
    trace is linked to a conversation once its answer was saved there with
    its ``trace_id``. Open one with ``GET /admin/traces/{id}`` for the
    passages and stage timings.
    """
    rows = await admin_data.list_traces(limit, conversation_id)
    return AdminTracesResponse(traces=[AdminTraceSummary(**row) for row in rows])


@router.get(
    "/traces/{trace_id}", response_model=AdminTrace, summary="Read one answer trace"
)
async def admin_trace(trace_id: UUID) -> AdminTrace:
    """Why one answer came out as it did: tiers tried, passages, timings.

    Passages are references (path, chunk index, score, rank, cited), never
    text; read the text with ``GET /admin/chunks`` while it is still indexed.
    """
    trace = await admin_data.get_trace(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    return AdminTrace(**trace)


@router.get(
    "/conversations",
    response_model=AdminConversationsResponse,
    summary="List conversations",
)
async def admin_conversations(
    limit: int = Query(default=50, ge=1, le=MAX_CONVERSATIONS_PER_PAGE),
    offset: int = Query(default=0, ge=0),
) -> AdminConversationsResponse:
    """Every chat, most recently active first, with its message count (#185).

    Paged with ``limit`` and ``offset``; ``total`` counts all chats. Open one
    with ``GET /admin/conversations/{id}`` to read its turns.
    """
    rows, total = await admin_data.list_conversations(limit, offset)
    return AdminConversationsResponse(
        conversations=[AdminConversationSummary(**row) for row in rows], total=total
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=AdminConversationDetail,
    summary="Read one conversation",
)
async def admin_conversation(conversation_id: UUID) -> AdminConversationDetail:
    """Each turn of one chat with the citations stored with it (#185).

    An answer saved with its ``trace_id`` carries that id, so the admin page
    can open the trace behind it.
    """
    chat = await admin_data.get_conversation(conversation_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return AdminConversationDetail(**chat)


@router.delete(
    "/conversations",
    response_model=AdminClearConversationsResponse,
    summary="Clear all chat history",
)
async def admin_clear_conversations() -> AdminClearConversationsResponse:
    """Delete every conversation, its messages and every answer trace.

    Documents stay indexed. Traces go too, linked or not, because each one
    holds a question the user asked (#184). Never refused for a running job
    (#230): no background job writes chats, messages or traces.
    """
    removed = await admin_data.clear_conversations()
    logger.info("Admin: cleared conversations %s", removed)
    return AdminClearConversationsResponse(**removed)


@router.delete(
    "/index", response_model=AdminClearIndexResponse, summary="Clear the index"
)
async def admin_clear_index(
    namespace: Literal["raw", "wiki", "all"] = Query(
        description="raw = documents, wiki = compiled pages, all = both + sources."
    ),
) -> AdminClearIndexResponse:
    """Delete indexed chunks. ``namespace`` is required: there is no default.

    ``wiki`` removes compiled pages (answers fall back to the documents);
    ``raw`` removes document chunks but keeps the source list so a re-sync
    restores them; ``all`` removes both and forgets the sources. Answers 409
    while an ingest, wiki compile or source sync is running, whatever the
    namespace (#230): ingest can start a wiki compile, and a compile reads
    the documents it summarises.
    """
    _refuse_while_writing("clear the index", INDEX_WRITERS)
    removed = await admin_data.clear_index(namespace)
    if namespace in ("wiki", "all"):
        wiki._wiki_status.reset()  # stop reporting pages that are gone
    logger.info("Admin: cleared index namespace=%s %s", namespace, removed)
    return AdminClearIndexResponse(**removed)


@router.delete(
    "/reminders",
    response_model=AdminClearRemindersResponse,
    summary="Clear bill facts and reminders",
)
async def admin_clear_reminders() -> AdminClearRemindersResponse:
    """Delete every extracted bill fact and reminder, and the Gmail sync cursor.

    The Gmail connection itself (the token file) is untouched; the next sync
    re-reads the lookback window and rebuilds the facts. Answers 409 while a
    Gmail sync is running (#230): it would write facts and its cursor back.
    """
    _refuse_while_writing("clear reminders", REMINDER_WRITERS)
    removed = await admin_data.clear_reminders()
    logger.info("Admin: cleared reminders %s", removed)
    return AdminClearRemindersResponse(**removed)


@router.post("/reset", response_model=AdminResetResponse, summary="Reset all data")
async def admin_reset() -> AdminResetResponse:
    """Return the install to empty: chats, traces, index, sources, facts, reminders.

    All in one transaction, so it either clears everything or nothing. The
    schema and OAuth token files are kept, so the app works immediately
    afterwards with no restart. Answers 409 while an ingest, wiki compile,
    source sync or Gmail sync is running, because deleting under a writer would leave
    half-written data behind; the folder watcher is stopped first.
    """
    _refuse_while_writing("reset", ALL_WRITERS)
    if watcher._watcher is not None:
        await watcher.watcher_stop()
    removed = await admin_data.clear_everything()
    ingest._ingest_status.reset()
    wiki._wiki_status.reset()
    sources._source_progress.clear()
    logger.info("Admin: reset all data %s", removed)
    return AdminResetResponse(**removed)
