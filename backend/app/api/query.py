"""The grounded RAG query endpoint.

Thin HTTP wrapper around :class:`~app.services.rag_service.RagService`,
which owns the wiki-first/raw-fallback routing and the strict refusal
contract. The only logic here is resolving the effective top-k: an
explicit ``top_k`` wins only when ``mode`` is omitted, otherwise the
per-mode default applies.
"""

import logging

from fastapi import APIRouter, HTTPException
from langchain_ollama import ChatOllama

from app.models.schemas import QueryRequest, QueryResponse
from app.services.rag_service import (
    MODE_CONFIGS,
    REFUSAL,
    OllamaAnswerer,
    RagService,
)
from app.services.retrieval import RetrievalService

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Retrieve top-k chunks, format the prompt, call the LLM.

    If retrieval comes up empty we short-circuit with the refusal
    sentence rather than letting the LLM make something up — the
    grounding rule is enforced *both* by the system prompt AND by the
    early return inside ``RagService``.
    """
    if "top_k" in req.model_fields_set and "mode" not in req.model_fields_set:
        effective_top_k = req.top_k
    else:
        effective_top_k = MODE_CONFIGS.get(req.mode, MODE_CONFIGS["medium"])["top_k"]

    try:
        return await RagService(
            retriever=RetrievalService(),
            answerer=OllamaAnswerer(chat_model=ChatOllama),
            refusal=REFUSAL,
        ).query(
            req.question,
            top_k=effective_top_k,
            mode=req.mode,
            conversation_context=req.conversation_context,
            artifact_files=req.artifact_files,
        )
    except Exception as exc:
        logger.error("Ollama query pipeline failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "The local AI model service is currently unavailable. "
                "Please ensure Ollama is running."
            ),
        ) from exc
