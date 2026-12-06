"""The grounded RAG query endpoints: JSON and streamed (#167).

Thin HTTP wrappers around :class:`~app.services.rag_service.RagService`,
which owns the wiki-first/raw-fallback routing and the strict refusal
contract. The only logic here is resolving the effective top-k (an explicit
``top_k`` wins only when ``mode`` is omitted, otherwise the per-mode default
applies) and turning failures into something the UI can show.

* ``POST /query`` returns the whole answer as JSON. API clients, the tests
  and the golden-set eval use it; it is unchanged by streaming.
* ``POST /query/stream`` takes the same body and returns Server-Sent Events
  (``status``, ``token``, ``done``, ``error``; protocol and refusal handling
  in ``app.services.answer_stream``). The browser reads it with ``fetch``
  because ``EventSource`` cannot POST. ``X-Accel-Buffering: no`` and
  ``Cache-Control: no-cache`` stop nginx and other proxies holding tokens
  back. Once the 200 is sent a failure can no longer change the status
  code, so it is reported as a final ``error`` event instead.

Both endpoints map a failure to one of two messages (:func:`_failure_message`):
Ollama's 404 for a model that is not pulled gets the ``ollama pull`` commands
that fix it (#204: ``/health`` reports Ollama up in that case, so "ensure
Ollama is running" sent users the wrong way); everything else keeps the
generic "ensure Ollama is running".
"""

import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from langchain_ollama import ChatOllama
from ollama import ResponseError

from app.core.config import settings
from app.models.schemas import QueryRequest, QueryResponse
from app.services.answer_stream import StreamEvent, error_event
from app.services.rag_service import (
    MODE_CONFIGS,
    REFUSAL,
    OllamaAnswerer,
    RagService,
)
from app.services.retrieval import RetrievalService
from app.services.trace_store import trace_sink

logger = logging.getLogger(__name__)

router = APIRouter()

MODEL_UNAVAILABLE = (
    "The local AI model service is currently unavailable. "
    "Please ensure Ollama is running."
)

# Ollama answers a request for a model it does not have with HTTP 404.
OLLAMA_MODEL_NOT_FOUND = 404


def _failure_message(exc: Exception) -> str:
    """What the UI should tell the user to do about a failed answer.

    Args:
        exc: The exception retrieval (embedding) or generation raised.

    Returns:
        The ``ollama pull`` commands for both configured models when Ollama
        reported a missing model, else :data:`MODEL_UNAVAILABLE`. Both
        models are named because a 404 from either one looks the same here
        and pulling one that is already present is a no-op.
    """
    if isinstance(exc, ResponseError) and exc.status_code == OLLAMA_MODEL_NOT_FOUND:
        return (
            "Ollama is running, but a model this app needs is not pulled. "
            f"Run `ollama pull {settings.llm_model}` and "
            f"`ollama pull {settings.embed_model}`, then ask again."
        )
    return MODEL_UNAVAILABLE


# Headers that keep every hop from buffering the event stream.
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _effective_top_k(req: QueryRequest) -> int:
    """Explicit ``top_k`` only when ``mode`` was omitted; else the mode's."""
    if "top_k" in req.model_fields_set and "mode" not in req.model_fields_set:
        return req.top_k
    return MODE_CONFIGS.get(req.mode, MODE_CONFIGS["medium"])["top_k"]


def _rag_service() -> RagService:
    """The production wiring: pgvector retrieval + the local Ollama model.

    Answers are traced (#184) unless ``TRACE_RETENTION_DAYS`` is 0.
    """
    return RagService(
        retriever=RetrievalService(),
        answerer=OllamaAnswerer(chat_model=ChatOllama),
        refusal=REFUSAL,
        trace_sink=trace_sink(),
    )


@router.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Retrieve top-k chunks, format the prompt, call the LLM.

    If retrieval comes up empty we short-circuit with the refusal
    sentence rather than letting the LLM make something up — the
    grounding rule is enforced *both* by the system prompt AND by the
    early return inside ``RagService``.
    """
    try:
        return await _rag_service().query(
            req.question,
            top_k=_effective_top_k(req),
            mode=req.mode,
            conversation_context=req.conversation_context,
            artifact_files=req.artifact_files,
        )
    except Exception as exc:
        logger.error("Ollama query pipeline failed: %s", exc)
        raise HTTPException(status_code=503, detail=_failure_message(exc)) from exc


async def _encode(events: AsyncIterator[StreamEvent]) -> AsyncIterator[str]:
    """Encode events as SSE; a failure becomes one final ``error`` event.

    The raw exception text stays in the server log: it can name hosts or
    internals, and the UI only needs to know what to do next.
    """
    try:
        async for event in events:
            yield event.to_sse()
    except Exception as exc:
        logger.error("Streamed query failed: %s", exc)
        yield error_event(_failure_message(exc)).to_sse()


@router.post(
    "/query/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def query_stream(req: QueryRequest) -> StreamingResponse:
    """Answer like ``POST /query``, streamed as Server-Sent Events.

    Events: ``status`` (searching / answering) before the first token,
    ``token`` text deltas, then one ``done`` with the same ``answer`` and
    ``sources`` ``POST /query`` would return, or ``error`` if the model
    fails. A refusal is never streamed in part: it only ever arrives whole,
    in ``done``, with no sources. Closing the connection stops generation.
    """
    events = _rag_service().stream(
        req.question,
        top_k=_effective_top_k(req),
        mode=req.mode,
        conversation_context=req.conversation_context,
        artifact_files=req.artifact_files,
    )
    return StreamingResponse(
        _encode(events), media_type="text/event-stream", headers=SSE_HEADERS
    )
