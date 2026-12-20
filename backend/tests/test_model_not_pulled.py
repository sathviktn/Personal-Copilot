"""A model that is not pulled gets its own message, not "start Ollama" (#204).

Found running the Compose stack from a fresh clone: with Ollama up but
``LLM_MODEL`` or ``EMBEDDING_MODEL`` not pulled, ``/health`` says Ollama is
fine while ``/query`` and ``/query/stream`` told the user to "ensure Ollama
is running". Ollama answers such a request with a 404 ``ResponseError``;
these tests pin that the API turns it into the ``ollama pull`` commands
that fix it, for both endpoints and for both the chat and the embedding
model, while every other failure keeps the generic message.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from ollama import ResponseError

from app.core.config import settings
from app.services.model_errors import MODEL_UNAVAILABLE

# monkeypatch targets: the production wiring builds these (#255).
RETRIEVAL_TARGET = "app.services.rag_service.RetrievalService"
CHAT_MODEL_TARGET = "app.services.chat_provider.ChatOllama"


NOT_FOUND = ResponseError("model 'qwen3:notpulled' not found", 404)


class _OneChunk:
    """``RetrievalService`` stand-in that returns one raw chunk."""

    async def retrieve(self, question: str, top_k: int = 5, **kwargs: Any) -> list:
        del question, top_k
        if kwargs.get("namespace") != "raw":
            return []
        return [
            Document(
                page_content="Plot 47.",
                metadata={"file_path": "garden.md", "namespace": "raw", "score": 0.9},
            )
        ]


class _EmbeddingNotPulled:
    """Retrieval fails the way a missing embedding model makes it fail."""

    async def retrieve(self, question: str, top_k: int = 5, **kwargs: Any) -> list:
        del question, top_k, kwargs
        raise NOT_FOUND


def _chat_raising(exc: Exception) -> type:
    """``ChatOllama`` stand-in whose calls raise ``exc``."""

    class _Model:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        async def ainvoke(self, messages: Any) -> Any:
            del messages
            raise exc

        async def astream(self, messages: Any) -> AsyncIterator[Any]:
            del messages
            raise exc
            yield  # pragma: no cover - makes this an async generator

    return _Model


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


def _stream_error(client: TestClient) -> str:
    """POST /query/stream and return the final ``error`` event's message."""
    body = client.post("/query/stream", json={"question": "Plot?"}).text
    last = body.strip().split("\n\n")[-1]
    lines = dict(line.split(": ", 1) for line in last.splitlines())
    assert lines["event"] == "error", body
    message: str = json.loads(lines["data"])["message"]
    return message


def _assert_names_the_pull_commands(message: str) -> None:
    assert f"ollama pull {settings.llm_model}" in message
    assert f"ollama pull {settings.embed_model}" in message
    assert "ensure Ollama is running" not in message


def test_query_names_the_pull_commands_when_the_chat_model_is_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RETRIEVAL_TARGET, _OneChunk)
    monkeypatch.setattr(CHAT_MODEL_TARGET, _chat_raising(NOT_FOUND))

    resp = client.post("/query", json={"question": "Plot?"})

    assert resp.status_code == 503
    _assert_names_the_pull_commands(resp.json()["detail"])


def test_query_names_the_pull_commands_when_the_embedding_model_is_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RETRIEVAL_TARGET, _EmbeddingNotPulled)

    resp = client.post("/query", json={"question": "Plot?"})

    assert resp.status_code == 503
    _assert_names_the_pull_commands(resp.json()["detail"])


def test_stream_names_the_pull_commands_when_a_model_is_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RETRIEVAL_TARGET, _OneChunk)
    monkeypatch.setattr(CHAT_MODEL_TARGET, _chat_raising(NOT_FOUND))

    _assert_names_the_pull_commands(_stream_error(client))


def test_other_ollama_errors_keep_the_generic_message(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a 404 means "not pulled"; a 500 from Ollama is something else."""
    monkeypatch.setattr(RETRIEVAL_TARGET, _OneChunk)
    monkeypatch.setattr(CHAT_MODEL_TARGET, _chat_raising(ResponseError("boom", 500)))

    resp = client.post("/query", json={"question": "Plot?"})

    assert resp.json()["detail"] == MODEL_UNAVAILABLE
    assert _stream_error(client) == MODEL_UNAVAILABLE
