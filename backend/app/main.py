"""Personal Copilot FastAPI entrypoint.

The app is a deliberately small modular monolith: this module only
builds the FastAPI instance, owns process-wide resources through the
lifespan handler (DB bootstrap, shared HTTP client), and wires the
feature routers from :mod:`app.api`. All endpoint logic and background
state live in their feature modules — see ``app/api/__init__.py`` for
the map.
"""

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    conversations,
    gmail,
    google_drive,
    health,
    ingest,
    query,
    reminders,
    sources,
    watcher,
    wiki,
)
from app.api.ingest import _cleanup_orphan_upload_dirs
from app.core.config import APP_VERSION, settings
from app.core.database import engine, init_db
from app.services import reminder_scheduler

logger = logging.getLogger(__name__)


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
        await app.state.http_client.aclose()
        await engine.dispose()


app = FastAPI(title="Personal Copilot API", version=APP_VERSION, lifespan=lifespan)

# CORS for the configured frontend origins. Defaults cover the Vite dev
# server; deployments can override via ``CORS_ORIGINS``.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(ingest.router)
app.include_router(wiki.router)
app.include_router(watcher.router)
app.include_router(google_drive.router)
app.include_router(gmail.router)
app.include_router(query.router)
app.include_router(conversations.router)
app.include_router(sources.router)
app.include_router(reminders.router)
