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


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(scope="session")
async def seeded_db(require_db):
    from app.services.ingestion import IngestService

    vault = Path(__file__).resolve().parents[2] / "workspace"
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


def test_ingest_endpoint_accepts_typed_local_source(
    require_db, client: TestClient
) -> None:
    """POST /ingest accepts the Phase 2 discriminated source payload."""
    vault = Path(__file__).resolve().parents[2] / "workspace"

    resp = client.post(
        "/ingest",
        json={"source": {"type": "local", "folder_path": str(vault)}},
    )

    assert resp.status_code in (200, 202)
    assert resp.json().get("status") == "started"


def test_wiki_status_endpoint(client: TestClient) -> None:
    """GET /wiki/status exposes compiler state without requiring Ollama."""
    resp = client.get("/wiki/status")

    assert resp.status_code == 200
    assert resp.json()["state"] in {"idle", "running", "done", "error"}


def test_watcher_status_endpoint(client: TestClient) -> None:
    """GET /watcher/status exposes opt-in watcher state."""
    resp = client.get("/watcher/status")

    assert resp.status_code == 200
    assert resp.json()["state"] in {"idle", "running", "error"}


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
    assert all("namespace" in s for s in body["sources"])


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
