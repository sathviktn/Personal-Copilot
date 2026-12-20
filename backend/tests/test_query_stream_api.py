"""``POST /query/stream``: Server-Sent Events over HTTP (#167).

The route is a thin wrapper around ``RagService.stream``; these tests pin
the HTTP contract the frontend and the proxies rely on: the media type,
the no-buffering headers, the wire format of each event, and that a model
failure mid-answer becomes a final ``error`` event instead of a dropped
connection. Retrieval and ``ChatOllama`` are replaced with fakes, so the
real ``OllamaAnswerer`` prompt path still runs without Ollama or Postgres.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.services.rag_service import REFUSAL

# monkeypatch targets: the production wiring builds these (#255).
RETRIEVAL_TARGET = "app.services.rag_service.RetrievalService"
CHAT_MODEL_TARGET = "app.services.chat_provider.ChatOllama"


class _FakeRetrieval:
    """Stands in for ``RetrievalService``: one raw chunk, no wiki pages."""

    async def retrieve(
        self,
        question: str,
        top_k: int = 5,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        del question, top_k, file_paths
        if namespace != "raw":
            return []
        return [
            Document(
                page_content="Robin lives in Wellington.",
                metadata={
                    "file_path": "notes/sat.md",
                    "namespace": "raw",
                    "score": 0.8,
                },
            )
        ]


class _Chunk:
    def __init__(self, content: str) -> None:
        self.content = content


def _streaming_model(pieces: list[str | Exception]) -> type:
    """A ``ChatOllama`` stand-in whose ``astream`` yields ``pieces``."""

    class _Model:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        async def astream(self, messages: Any) -> AsyncIterator[_Chunk]:
            del messages
            for piece in pieces:
                if isinstance(piece, Exception):
                    raise piece
                yield _Chunk(piece)

    return _Model


def _events(body: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse an SSE body into ``(event, data)`` pairs."""
    parsed = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        parsed.append((lines["event"], json.loads(lines["data"])))
    return parsed


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


def _patch(monkeypatch: pytest.MonkeyPatch, pieces: list[str | Exception]) -> None:
    monkeypatch.setattr(RETRIEVAL_TARGET, _FakeRetrieval)
    monkeypatch.setattr(CHAT_MODEL_TARGET, _streaming_model(pieces))


def test_stream_returns_unbuffered_event_stream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Media type plus the headers that stop proxies buffering the answer."""
    _patch(monkeypatch, ["Robin lives ", "in Wellington."])

    resp = client.post("/query/stream", json={"question": "Where does Robin live?"})

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["x-accel-buffering"] == "no"


def test_stream_sends_status_tokens_then_done(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, ["Robin lives ", "in Wellington."])

    events = _events(
        client.post("/query/stream", json={"question": "Where does Robin live?"}).text
    )

    assert [name for name, _ in events] == [
        "status",
        "status",
        "token",
        "token",
        "done",
    ]
    assert events[-1][1]["answer"] == "Robin lives in Wellington."
    assert events[-1][1]["sources"][0]["file_path"] == "notes/sat.md"


def test_stream_refusal_is_one_done_without_tokens(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, ["I don't have that ", "information in your documents."])

    events = _events(client.post("/query/stream", json={"question": "Age?"}).text)

    assert [name for name, _ in events if name != "status"] == ["done"]
    assert events[-1][1] == {"answer": REFUSAL, "sources": [], "trace_id": None}


def test_model_failure_mid_stream_ends_with_an_error_event(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Partial tokens stay; the stream closes with a readable ``error``."""
    _patch(monkeypatch, ["Robin lives ", ConnectionError("connection refused")])

    events = _events(client.post("/query/stream", json={"question": "Where?"}).text)

    names = [name for name, _ in events]
    assert names[-1] == "error"
    assert "done" not in names
    assert "Ollama" in events[-1][1]["message"]
    assert "connection refused" not in events[-1][1]["message"]


def test_stream_validates_the_request_like_query(client: TestClient) -> None:
    """Same ``QueryRequest`` body: an empty question is a 422, not a stream."""
    resp = client.post("/query/stream", json={"question": ""})

    assert resp.status_code == 422
