"""Integration tests for the FastAPI surface.

`/health` runs unconditionally (its internal Ollama/DB probes just
flip the bool fields). `/ingest` and `/query` are gated on the DB via
`require_db`, and the three `/query` tests are also gated on Ollama.
The `seeded_db` fixture re-ingests `workspace/` once per session so
the grounded-answer test has chunks to cite.
"""

from pathlib import Path

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient


class FakeEmbeddings:
    """Deterministic embedding stub for API tests that exercise ingestion."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.01] * 768 for _ in texts]


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(scope="session")
async def seeded_db(require_db):
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService

    vault = Path(__file__).resolve().parents[2] / "workspace"
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=str(vault), source_type="local")


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ingest_endpoint_accepts_folder(require_db, client: TestClient) -> None:
    """POST /ingest returns {'status': 'started'} (work happens in background)."""
    vault = Path(__file__).resolve().parents[2] / "workspace"

    resp = client.post("/ingest", json={"folder_path": str(vault)})

    assert resp.status_code in (200, 202)
    assert resp.json().get("status") == "started"


def test_ingest_upload_accepts_folder_files(
    require_db, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /ingest/upload accepts browser-picked folder files."""
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    files = [
        (
            "files",
            (
                "notes.md",
                b"# Upload Notes\n\nSat works on local RAG.",
                "text/markdown",
            ),
        )
    ]
    data = {"folder_label": "picked-folder", "relative_paths": "notes.md"}

    resp = client.post("/ingest/upload", data=data, files=files)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "started"
    status = client.get("/ingest/status").json()
    assert status["folder_label"] == "picked-folder"
    assert status["files"][0]["file_path"] == "notes.md"
    assert status["files"][0]["status"] == "ingested"


def test_query_endpoint_returns_answer(
    require_ollama, seeded_db, client: TestClient
) -> None:
    """POST /query returns an answer string and source citations."""
    resp = client.post(
        "/query", json={"question": "What are Sat's skills?", "top_k": 5}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert "answer" in body and isinstance(body["answer"], str)
    assert "sources" in body and isinstance(body["sources"], list)


def test_query_greeting_returns_conversational_reply(client: TestClient) -> None:
    """Small talk should be fast and not require document retrieval."""
    resp = client.post("/query", json={"question": "hi there"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "Hi, how can I help you?"
    assert body["sources"] == []


def test_query_retrieval_text_includes_chat_and_artifact_context() -> None:
    """Vague follow-ups get file/chat context before embedding retrieval."""
    from app.main import _build_retrieval_query
    from app.models.schemas import QueryRequest

    req = QueryRequest(
        question="who is that person?",
        conversation_context="User was looking at an OT FCA report.",
        artifact_files=["Kian Shivanna's OT FCA report.pdf"],
    )

    retrieval_query = _build_retrieval_query(req)

    assert "who is that person?" in retrieval_query
    assert "OT FCA report" in retrieval_query
    assert "Kian Shivanna's OT FCA report.pdf" in retrieval_query


def test_query_grounded_answer(
    require_ollama, seeded_db, client: TestClient
) -> None:
    """A grounded question cites at least one source from the vault."""
    resp = client.post(
        "/query", json={"question": "What is Sat's current project?", "top_k": 5}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["sources"]) >= 1
    assert any(
        s.get("file_path", "").endswith((".md", ".pdf")) for s in body["sources"]
    )


def test_query_unknown_returns_not_found_message(
    require_ollama, seeded_db, client: TestClient
) -> None:
    """An off-topic question must trigger the strict-grounding refusal."""
    resp = client.post(
        "/query",
        json={
            "question": "What is the capital of the planet Zog in galaxy Andromeda-7?",
            "top_k": 5,
        },
    )

    assert resp.status_code == 200
    answer = resp.json()["answer"].lower()
    assert "i don't have that information in your documents" in answer
