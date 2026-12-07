"""Personal Copilot FastAPI entrypoint.

The app is a deliberately small modular monolith: this module only
builds the FastAPI instance, owns process-wide resources through the
lifespan handler (DB bootstrap, shared HTTP client), and wires the
feature routers from :mod:`app.api`. All endpoint logic and background
state live in their feature modules — see ``app/api/__init__.py`` for
the map. It also fixes the middleware order: the request guards from
:mod:`app.core.request_guards` (Host, Origin, upload size) around CORS,
explained where they are added.
"""

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    admin,
    conversations,
    gmail,
    google_drive,
    health,
    ingest,
    knowledge,
    query,
    reminders,
    sources,
    watcher,
    wiki,
)
from app.api.ingest import _cleanup_orphan_upload_dirs
from app.core.config import APP_VERSION, settings
from app.core.database import engine, init_db
from app.core.log_config import configure_logging
from app.core.request_guards import (
    HostGuardMiddleware,
    OriginGuardMiddleware,
    UploadLimitMiddleware,
)
from app.services import reminder_scheduler, trace_store

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan: run DB bootstrap and own shared async resources.

    Doing this in the lifespan (not at import) lets the test suite spin
    up the app without forcing every test to wait for Postgres. The HTTP
    client and DB engine are closed on shutdown so reloads and tests do
    not leak sockets.
    """
    configure_logging(settings.log_level)  # LOG_LEVEL (#255)
    await _cleanup_orphan_upload_dirs()
    try:
        await init_db()
    except Exception as exc:
        logger.error("Database initialization failed on startup: %s", exc)
    app.state.http_client = httpx.AsyncClient(timeout=2)
    admin.warn_if_misconfigured()
    # Answer traces (#184): prune past TRACE_RETENTION_DAYS now, then every
    # TRACE_PRUNE_INTERVAL_MINUTES. Runs with tracing off too (0 days), which
    # clears the traces stored before it was switched off.
    trace_store.start_prune_loop()
    # Gmail poll loop (#73): only when the user opted in; every /gmail/*
    # route 404s otherwise, and no Google call is ever made.
    if settings.gmail_enabled:
        gmail.start_sync_loop()
        # Reminder scheduler (#78): reminders only exist via Gmail in M5, so
        # the firing loop shares Gmail's opt-in switch.
        reminder_scheduler.start_scheduler_loop()
    try:
        yield
    finally:
        reminder_scheduler.stop_scheduler_loop()
        await gmail.stop_sync_loop()
        await trace_store.stop()  # also flushes pending trace writes
        await app.state.http_client.aclose()
        await engine.dispose()


# Swagger groups: one tag per feature area, in the order a reader meets
# them. Tags are attached where each router is included below, so a route
# module never has to repeat its own tag (#161).
OPENAPI_TAGS: list[dict[str, str]] = [
    {"name": "chat", "description": "Ask grounded questions; saved conversations."},
    {"name": "sources", "description": "Folders the assistant answers from."},
    {
        "name": "knowledge",
        "description": "See which files and passages are indexed (read-only).",
    },
    {"name": "ingest", "description": "One-off folder ingest and chat uploads."},
    {"name": "wiki", "description": "Compile documents into wiki pages."},
    {"name": "watcher", "description": "Re-index a folder when files change."},
    {"name": "reminders", "description": "Bill reminders (experimental)."},
    {"name": "gmail", "description": "Read-only Gmail (experimental, off by default)."},
    {
        "name": "google-drive",
        "description": "Drive source (experimental, off by default).",
    },
    {"name": "system", "description": "Liveness and dependency checks."},
    {
        "name": "admin",
        "description": (
            "Inspect, clear and reset, for testing and operations. Off by "
            "default (`ADMIN_API_ENABLED`); needs the `X-Admin-Token` header."
        ),
    },
]

app = FastAPI(
    title="Personal Copilot API",
    version=APP_VERSION,
    lifespan=lifespan,
    description=(
        "Local-first assistant that answers only from your own documents. "
        "Everything runs on this machine. Routes under **admin** are for "
        "testing and operations and are disabled unless explicitly enabled."
    ),
    openapi_tags=OPENAPI_TAGS,
)

# Middleware order (#98, #99, #101). Starlette runs the LAST one added
# FIRST, so they are added innermost-first below. A request meets them as:
#
#   1. HostGuardMiddleware   400 unless Host is in ALLOWED_HOSTS. First,
#      because a request for a name we do not own (DNS rebinding) is not
#      for this app at all: nothing else, not even CORS, should answer it.
#   2. OriginGuardMiddleware 403 for POST/PUT/PATCH/DELETE from an Origin
#      outside CORS_ORIGINS. Before CORS and every route, so a refused write
#      never starts a job; OPTIONS preflights pass through to CORS.
#   3. CORSMiddleware        answers preflights, adds the CORS headers.
#   4. UploadLimitMiddleware 413 for POST /ingest/upload over
#      MAX_UPLOAD_TOTAL_MB. Inside CORS so the cross-origin Compose UI can
#      read the 413's sentence; after the Origin guard so a foreign page
#      learns nothing from it.
app.add_middleware(UploadLimitMiddleware)
# CORS for the configured frontend origins. Defaults cover the Vite dev
# server; deployments can override via ``CORS_ORIGINS``.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(OriginGuardMiddleware)
app.add_middleware(HostGuardMiddleware)

app.include_router(health.router, tags=["system"])
app.include_router(ingest.router, tags=["ingest"])
app.include_router(wiki.router, tags=["wiki"])
app.include_router(watcher.router, tags=["watcher"])
app.include_router(google_drive.router, tags=["google-drive"])
app.include_router(gmail.router, tags=["gmail"])
app.include_router(query.router, tags=["chat"])
app.include_router(conversations.router, tags=["chat"])
app.include_router(sources.router, tags=["sources"])
app.include_router(knowledge.router, tags=["knowledge"])
app.include_router(reminders.router, tags=["reminders"])
# Tagged "admin" and token-gated inside the router itself (#161).
app.include_router(admin.router)
