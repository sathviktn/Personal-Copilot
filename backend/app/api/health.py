"""Liveness and dependency-probe endpoint.

``/health`` always returns 200 when the API process is up; the booleans
in the body carry the real state of Ollama and Postgres. The frontend
polls this every 30 s to drive the sidebar health dot.

It also reports *degraded* states (#32) kept by :mod:`app.core.health_state`:
the hybrid-search full-text leg falling back to vector-only, and the last
background-job error. Since ADR-011 (#308) it also reports the chat
model's provider (``chat``): Ollama, or an OpenAI-style server asked for its
model list. Importing this module installs the logging handler
that captures those errors (``app.main`` always imports it).
"""

import asyncio
import logging
from typing import Literal

import httpx
from fastapi import APIRouter, Request
from sqlalchemy import text

from app.core import health_state
from app.core.config import APP_VERSION, is_local_address, settings
from app.core.database import AsyncSessionLocal
from app.models.schemas import (
    BackgroundErrorInfo,
    ChatStatus,
    FeatureFlags,
    HealthResponse,
    ModelStatus,
)
from app.services.chat_provider import OpenAICompatibleProvider, active_provider

logger = logging.getLogger(__name__)

# Capture background-job ERROR logs from now on (idempotent).
health_state.install_error_capture()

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


async def _ollama_version(client: httpx.AsyncClient) -> str | None:
    """Return the Ollama server version from ``/api/version`` (#22).

    ``None`` when Ollama is unreachable or answers with anything other than
    ``{"version": "<str>"}`` — the field is informational, so a probe
    failure must never fail ``/health``. Catches ``Exception`` like
    :func:`_ollama_healthy`: e.g. ``httpx.InvalidURL`` (a control character
    in ``OLLAMA_BASE_URL``) is *not* an ``httpx.HTTPError``. Docs state the
    minimum supported version; this lets users (and the UI) compare.
    """
    try:
        resp = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/version")
        if resp.status_code != 200:
            return None
        version = resp.json().get("version")
    except Exception:
        return None
    return version if isinstance(version, str) else None


async def _pulled_models(client: httpx.AsyncClient) -> set[str] | None:
    """Return the names Ollama's ``/api/tags`` lists, or ``None`` if unknown.

    ``None`` covers every failure (unreachable, non-200, not a model list):
    the caller reports "could not check", never "missing". Catches
    ``Exception`` for the same reason as :func:`_ollama_version`.
    """
    try:
        resp = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
        if resp.status_code != 200:
            return None
        models = resp.json().get("models")
    except Exception:
        return None
    if not isinstance(models, list):
        return None
    names = (m.get("name") for m in models if isinstance(m, dict))
    return {name for name in names if isinstance(name, str)}


def _is_pulled(name: str, pulled: set[str]) -> bool:
    """Match a configured name the way ``ollama pull`` resolves it.

    An untagged name means ``:latest`` (``nomic-embed-text`` is listed as
    ``nomic-embed-text:latest``); a tagged one must match exactly, so
    ``qwen3:14b`` is not satisfied by ``qwen3:8b``.
    """
    return name in pulled or (":" not in name and f"{name}:latest" in pulled)


async def _model_statuses(client: httpx.AsyncClient) -> list[ModelStatus]:
    """Whether the configured embedding and chat models are pulled (#207).

    The chat row only while Ollama is the chat provider: with another one
    Ollama serves embeddings only (ADR-011), and ``chat`` reports the model.
    """
    pulled = await _pulled_models(client)

    def status(role: Literal["embedding", "chat"], name: str) -> ModelStatus:
        present = None if pulled is None else _is_pulled(name, pulled)
        return ModelStatus(role=role, name=name, present=present)

    statuses = [status("embedding", settings.embed_model)]
    if settings.llm_provider == "ollama":
        statuses.append(status("chat", settings.llm_model))
    return statuses


async def _listed_chat_models(
    provider: OpenAICompatibleProvider | None,
) -> list[str] | None:
    """The OpenAI-style server's model list; ``None`` for Ollama or unknown."""
    return None if provider is None else await provider.list_models()


async def _model_report(
    client: httpx.AsyncClient,
) -> tuple[list[ModelStatus], ChatStatus]:
    """``models`` and the ADR-011 ``chat`` object, probed concurrently."""
    provider = active_provider()
    other = provider if isinstance(provider, OpenAICompatibleProvider) else None
    models, listed = await asyncio.gather(
        _model_statuses(client), _listed_chat_models(other)
    )
    if other is None:
        row = next((m for m in models if m.role == "chat"), None)
        present = row.present if row else None
    else:
        present = None if listed is None else settings.llm_model in listed
    chat = ChatStatus(
        provider=provider.kind,
        is_local=is_local_address(provider.base_url),
        model=settings.llm_model,
        model_present=present,
    )
    return models, chat


async def _probe_ollama(client: httpx.AsyncClient) -> tuple[bool, str | None]:
    """Run the liveness and version probes concurrently.

    Each has the client's 2-second timeout; running them together keeps a
    hung Ollama from costing ``/health`` ~4 s instead of ~2 s.
    """
    return await asyncio.gather(_ollama_healthy(client), _ollama_version(client))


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
            (ollama, ollama_version), (models, chat) = await _probe_all(
                transient_client
            )
    else:
        (ollama, ollama_version), (models, chat) = await _probe_all(http_client)

    return HealthResponse(
        status="ok",
        version=APP_VERSION,
        ollama=ollama,
        ollama_version=ollama_version,
        db=await _db_healthy(),
        models=models,
        chat=chat,
        # The configured model, not a probe: the hardware tier in use (#206).
        llm_model=settings.llm_model,
        llm_num_ctx=settings.llm_num_ctx,
        features=FeatureFlags(
            gmail=settings.gmail_enabled,
            google_drive=settings.google_drive_enabled,
        ),
        **_degraded_fields(),
    )


async def _probe_all(
    client: httpx.AsyncClient,
) -> tuple[tuple[bool, str | None], tuple[list[ModelStatus], ChatStatus]]:
    """Run the Ollama probes and the model check concurrently (one ~2 s budget)."""
    return await asyncio.gather(_probe_ollama(client), _model_report(client))


def _degraded_fields() -> dict:
    """Build the #32 degraded-state fields from :mod:`health_state`."""
    if settings.hybrid_search_enabled:
        hybrid, hybrid_error = health_state.hybrid_search_status()
    else:
        hybrid, hybrid_error = "disabled", None
    last = health_state.last_background_error()
    return {
        "hybrid_search": hybrid,
        "hybrid_search_error": hybrid_error,
        "last_background_error": (
            BackgroundErrorInfo(source=last.source, message=last.message, at=last.at)
            if last
            else None
        ),
        "degraded": hybrid == "degraded" or health_state.background_error_is_recent(),
    }
