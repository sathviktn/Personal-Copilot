"""Integration tests for the FastAPI surface.

`/health` runs unconditionally (its internal Ollama/DB probes just
flip the bool fields). `/ingest` and `/query` are gated on the DB via
`require_db`, and the three `/query` tests are also gated on Ollama.
The `seeded_db` fixture creates a deterministic temporary corpus so
tests never depend on the gitignored local `workspace/` folder.
"""

from io import BytesIO
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from langchain_core.documents import Document


class FakeEmbeddings:
    """Deterministic embedding stub for API tests that exercise ingestion."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.01] * 768 for _ in texts]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)


class FakeBackgroundTasks:
    """Collect scheduled background calls without executing them."""

    def __init__(self) -> None:
        self.tasks: list[tuple] = []

    def add_task(self, func, *args, **kwargs) -> None:
        """Record a background task exactly like FastAPI would schedule it."""
        self.tasks.append((func, args, kwargs))


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(scope="session")
async def seeded_db(require_db, tmp_path_factory: pytest.TempPathFactory):
    """Seed the test DB from controlled files instead of personal workspace data."""
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService

    vault = tmp_path_factory.mktemp("api-corpus")
    (vault / "sat-profile.md").write_text(
        "# Sat Profile\n\n"
        "Sat's skills include AI engineering, senior software engineering, "
        "DevOps, FastAPI, React, PostgreSQL, pgvector, and local RAG systems.\n\n"
        "The Personal Copilot project deadline is phase-based across multiple weeks.",
        encoding="utf-8",
    )
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=str(vault), source_type="local")


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ingest_endpoint_accepts_folder(
    require_db,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """POST /ingest returns {'status': 'started'} (work happens in background)."""
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    vault = tmp_path / "ingest-corpus"
    vault.mkdir()
    (vault / "notes.md").write_text(
        "# Notes\n\nSat works on local RAG.",
        encoding="utf-8",
    )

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


def test_ingest_upload_rejects_oversized_files(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files over the configured per-file limit become failed artifacts."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "max_upload_file_mb", 1)

    resp = client.post(
        "/ingest/upload",
        data={"folder_label": "picked-folder", "relative_paths": "large.md"},
        files=[
            (
                "files",
                ("large.md", b"x" * (1024 * 1024 + 1), "text/markdown"),
            )
        ],
    )

    assert resp.status_code == 200
    status = client.get("/ingest/status").json()
    assert status["files"] == [
        {
            "file_path": "large.md",
            "status": "failed",
            "chunks": 0,
            "error": "File exceeds 1 MB limit",
        }
    ]


def test_ingest_status_store_returns_isolated_snapshots() -> None:
    """Status snapshots must not expose mutable store internals."""
    from app.main import _IngestStatusStore

    store = _IngestStatusStore()
    snapshot = store.snapshot()
    snapshot["files"].append(
        {"file_path": "leaked.md", "status": "failed", "chunks": 0}
    )
    snapshot["state"] = "done"

    fresh_snapshot = store.snapshot()
    assert fresh_snapshot["files"] == []
    assert fresh_snapshot["state"] == "idle"


@pytest.mark.asyncio
async def test_ingest_initializes_status_before_background_task() -> None:
    """Polling immediately after POST /ingest should see the new running job."""
    import app.main as main_module
    from app.models.schemas import IngestRequest

    main_module._ingest_status.complete(
        {"documents": 2, "chunks": 4, "files": [{"file_path": "old.md"}]}
    )
    background = FakeBackgroundTasks()

    resp = await main_module.ingest(
        IngestRequest(folder_path="/tmp/new-vault"),
        background,
    )

    assert resp == {"status": "started"}
    assert main_module._ingest_status.snapshot()["state"] == "running"
    assert main_module._ingest_status.snapshot()["folder_label"] == "/tmp/new-vault"
    assert len(background.tasks) == 1


@pytest.mark.asyncio
async def test_ingest_rejects_concurrent_job() -> None:
    """A second folder ingest must not start while one is already running."""
    import app.main as main_module
    from app.models.schemas import IngestRequest

    main_module._ingest_status.reset_running("active")

    with pytest.raises(HTTPException) as exc_info:
        await main_module.ingest(
            IngestRequest(folder_path="/tmp/new-vault"),
            FakeBackgroundTasks(),
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "An ingestion job is already running"
    main_module._ingest_status.fail("test cleanup")


@pytest.mark.asyncio
async def test_ingest_upload_initializes_status_before_background_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polling immediately after upload should see running state and rejections."""
    import app.main as main_module

    temp_upload_root = tmp_path / "upload-temp"
    monkeypatch.setattr(
        main_module.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )
    main_module._ingest_status.complete({"documents": 1, "chunks": 1, "files": []})
    background = FakeBackgroundTasks()

    resp = await main_module.ingest_upload(
        background,
        folder_label="picked-folder",
        relative_paths=["skip.txt"],
        files=[UploadFile(file=BytesIO(b"skip me"), filename="skip.txt")],
    )

    snapshot = main_module._ingest_status.snapshot()
    assert resp == {"status": "started"}
    assert snapshot["state"] == "running"
    assert snapshot["folder_label"] == "picked-folder"
    assert snapshot["files"] == [
        {
            "file_path": "skip.txt",
            "status": "failed",
            "chunks": 0,
            "error": "Unsupported file type",
        }
    ]
    assert len(background.tasks) == 1


@pytest.mark.asyncio
async def test_ingest_upload_rejects_concurrent_job() -> None:
    """Folder uploads share the same single active ingest slot."""
    import app.main as main_module

    main_module._ingest_status.reset_running("active")

    with pytest.raises(HTTPException) as exc_info:
        await main_module.ingest_upload(
            FakeBackgroundTasks(),
            folder_label="picked-folder",
            relative_paths=["notes.md"],
            files=[UploadFile(file=BytesIO(b"# Notes"), filename="notes.md")],
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "An ingestion job is already running"
    main_module._ingest_status.fail("test cleanup")


def test_safe_relative_path_rejects_empty_and_current_dir() -> None:
    """Upload paths must point to files, not the temp directory root."""
    from app.main import _safe_relative_path

    assert _safe_relative_path("") is None
    assert _safe_relative_path("   ") is None
    assert _safe_relative_path(".") is None


def test_safe_relative_path_rejects_windows_traversal() -> None:
    """Backslash traversal must be rejected before writing upload bytes."""
    from app.main import _safe_relative_path

    assert _safe_relative_path(r"C:\temp\note.md") is None
    assert _safe_relative_path(r"..\..\etc\passwd") is None
    assert _safe_relative_path(r"\root-relative.md") is None


def test_safe_relative_path_normalizes_windows_separators() -> None:
    """Safe Windows-style relative paths should stay inside the temp root."""
    from app.main import _safe_relative_path

    assert _safe_relative_path(r"folder\note.md") == Path("folder/note.md")


def test_cors_allows_localhost_and_loopback_dev_origins() -> None:
    """Developers may open Vite through localhost or 127.0.0.1."""
    from starlette.middleware.cors import CORSMiddleware

    from app.main import app

    cors_middleware = next(
        middleware
        for middleware in app.user_middleware
        if middleware.cls is CORSMiddleware
    )

    assert set(cors_middleware.kwargs["allow_origins"]) == {
        "http://localhost:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
    }


def test_ingest_upload_cleans_temp_folder_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed upload write should not leak the temporary ingest directory."""
    import app.main as main_module

    temp_upload_root = tmp_path / "upload-temp"
    client = TestClient(main_module.app, raise_server_exceptions=False)
    monkeypatch.setattr(
        main_module.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )

    def fail_upload_save(upload, destination: Path, max_bytes: int) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(main_module, "_save_upload_file", fail_upload_save)

    resp = client.post(
        "/ingest/upload",
        data={"folder_label": "picked-folder", "relative_paths": "notes.md"},
        files=[
            (
                "files",
                ("notes.md", b"# Upload Notes", "text/markdown"),
            )
        ],
    )

    assert resp.status_code == 500
    assert not temp_upload_root.exists()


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


@pytest.mark.parametrize("question", ["", "   "])
def test_query_request_rejects_blank_questions(question: str) -> None:
    """Blank questions should fail validation before embeddings or retrieval."""
    from pydantic import ValidationError

    from app.models.schemas import QueryRequest

    with pytest.raises(ValidationError):
        QueryRequest(question=question)


def test_query_uses_explicit_top_k_when_mode_omitted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy callers can still set top_k without also sending mode."""
    import app.main as main_module

    observed: dict[str, int] = {}

    class FakeRetrievalService:
        async def retrieve(self, question: str, top_k: int) -> list[Document]:
            observed["top_k"] = top_k
            return [
                Document(
                    page_content="Sat works on Personal Copilot.",
                    metadata={
                        "file_path": "notes.md",
                        "page_number": 1,
                        "chunk_index": 0,
                        "score": 0.99,
                    },
                )
            ]

    class FakeChatOllama:
        def __init__(self, **kwargs) -> None:
            pass

        async def ainvoke(self, messages):
            return type(
                "FakeResponse",
                (),
                {"content": "Sat works on Personal Copilot."},
            )()

    monkeypatch.setattr(main_module, "RetrievalService", FakeRetrievalService)
    monkeypatch.setattr(main_module, "ChatOllama", FakeChatOllama)

    resp = client.post("/query", json={"question": "What project?", "top_k": 3})

    assert resp.status_code == 200
    assert observed["top_k"] == 3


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
