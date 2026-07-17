"""Liveness and dependency-probe endpoint.

``/health`` always returns 200 when the API process is up; the booleans
in the body carry the real state of Ollama and Postgres. The frontend
polls this every 30 s to drive the sidebar health dot.
"""

import logging

import httpx
from fastapi import APIRouter, Request
from sqlalchemy import text

from app.core.config import APP_VERSION, settings
from app.core.database import AsyncSessionLocal
from app.models.schemas import HealthResponse

logger = logging.getLogger(__name__)

router = APIRouter()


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


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    """Liveness + dependency probe.

    Always returns 200 if the API process is up — the bools in the body
    convey the actual state of each dependency.
    """
    http_client = getattr(request.app.state, "http_client", None)
    if http_client is None:
        # Some tests call the app without entering lifespan. Production requests
        # use the shared client from app.state; this fallback keeps the endpoint
        # robust.
        async with httpx.AsyncClient(timeout=2) as transient_client:
            ollama = await _ollama_healthy(transient_client)
    else:
        ollama = await _ollama_healthy(http_client)

    return HealthResponse(
        status="ok",
        version=APP_VERSION,
        ollama=ollama,
        db=await _db_healthy(),
    )
