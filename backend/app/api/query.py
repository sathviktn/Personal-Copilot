"""The grounded RAG query endpoints: JSON and streamed (#167).

Thin HTTP wrappers around :class:`~app.services.rag_service.RagService`,
which owns the wiki-first/raw-fallback routing and the strict refusal
contract. The only logic here is looking up the mode's top-k and turning
failures into something the UI can show.

* ``POST /query`` returns the whole answer as JSON. API clients, the tests
  and the golden-set eval use it; it is unchanged by streaming.
* ``POST /query/stream`` takes the same body and returns Server-Sent Events
  (``status``, ``token``, ``done``, ``error``; protocol and refusal handling
  in ``app.services.answer_stream``). The browser reads it with ``fetch``
  because ``EventSource`` cannot POST. ``X-Accel-Buffering: no`` and
  ``Cache-Control: no-cache`` stop nginx and other proxies holding tokens
  back. Once the 200 is sent a failure can no longer change the status
  code, so it is reported as a final ``error`` event instead.

Both endpoints map a failure to a message with
:func:`app.services.model_errors.failure_message`, shared with the MCP server.
"""

import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.models.schemas import QueryRequest, QueryResponse
from app.services.answer_stream import StreamEvent, error_event
from app.services.chat_model import answer_thinking
from app.services.model_errors import failure_message
from app.services.rag_service import MODE_CONFIGS, production_rag_service

logger = logging.getLogger(__name__)

router = APIRouter()

# Headers that keep every hop from buffering the event stream.
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _mode_top_k(req: QueryRequest) -> int:
    """How many chunks the request's retrieval mode asks for."""
    return MODE_CONFIGS[req.mode]["top_k"]


@router.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Retrieve top-k chunks, format the prompt, call the LLM.

    If retrieval comes up empty we short-circuit with the refusal
    sentence rather than letting the LLM make something up — the
    grounding rule is enforced *both* by the system prompt AND by the
    early return inside ``RagService``.
    """
    try:
        with answer_thinking(req.thinking):
            return await production_rag_service().query(
                req.question,
                top_k=_mode_top_k(req),
                mode=req.mode,
                conversation_context=req.conversation_context,
                artifact_files=req.artifact_files,
            )
    except Exception as exc:
        logger.error("Ollama query pipeline failed: %s", exc)
        raise HTTPException(status_code=503, detail=failure_message(exc)) from exc


async def _thinking_scope(
    events: AsyncIterator[StreamEvent], thinking: bool | None
) -> AsyncIterator[StreamEvent]:
    """``events`` with the request's thinking choice in force (#291).

    The choice must be set inside the generator: the route returns before
    the response is streamed, so a block around the route would have ended.
    """
    with answer_thinking(thinking):
        async for event in events:
            yield event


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
        yield error_event(failure_message(exc)).to_sse()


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
    events = production_rag_service().stream(
        req.question,
        top_k=_mode_top_k(req),
        mode=req.mode,
        conversation_context=req.conversation_context,
        artifact_files=req.artifact_files,
    )
    return StreamingResponse(
        _encode(_thinking_scope(events, req.thinking)),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
