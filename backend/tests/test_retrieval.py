"""Tests for pgvector-backed semantic retrieval.

Requires a running Postgres + pgvector and Ollama (for embedding the
query). The seeded_retrieval fixture ingests a known document into a
clean test database, then hands tests a RetrievalService instance.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from weakref import WeakKeyDictionary

import pytest
import pytest_asyncio


class FakeQueryEmbeddings:
    """Embedding stub for retrieval unit tests."""

    async def aembed_query(self, question: str) -> list[float]:
        return [0.01] * 768


class FakeRetrievalResult:
    """Result object exposing SQLAlchemy's `.all()` shape."""

    def all(self) -> list:
        chunk = SimpleNamespace(
            content="Robin builds local RAG",
            file_path="notes.md",
            chunk_index=0,
            page_number=1,
            source_type="local",
        )
        return [(chunk, 0.1)]


class FakeRetrievalSession:
    """AsyncSession stand-in for retrieval tests."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def execute(self, stmt) -> FakeRetrievalResult:
        return FakeRetrievalResult()


class CapturingRetrievalSession:
    """AsyncSession stand-in that records the SQLAlchemy statement."""

    last_stmt = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def execute(self, stmt) -> FakeRetrievalResult:
        type(self).last_stmt = stmt
        return FakeRetrievalResult()


@pytest_asyncio.fixture
async def seeded_retrieval(require_db, require_ollama, tmp_path: Path):
    """Ingest a known document into a clean test DB and yield a retriever."""
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService  # noqa: I001
    from app.services.retrieval import RetrievalService

    vault = tmp_path / "retrieval-corpus"
    vault.mkdir()
    (vault / "sat-profile.md").write_text(
        "# Robin Profile\n\n"
        "Robin is a software engineer in Wellington with skills in AI engineering, "
        "DevOps, FastAPI, React, PostgreSQL, pgvector, and local RAG systems.\n\n"
        "The Personal Copilot project deadline is tracked by phase and week.",
        encoding="utf-8",
    )
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=vault, source_type="local")
    return RetrievalService()


async def test_retrieval_returns_chunks(
    require_ollama, require_db, seeded_retrieval
) -> None:
    """A meaningful query returns at least one chunk."""
    results = await seeded_retrieval.retrieve("What are Robin's skills?", top_k=5)

    assert isinstance(results, list)
    assert len(results) >= 1


async def test_retrieval_top_k(require_ollama, require_db, seeded_retrieval) -> None:
    """top_k caps the number of returned chunks."""
    results = await seeded_retrieval.retrieve("Robin", top_k=3)

    assert len(results) <= 3


async def test_retrieval_cosine_similarity(
    require_ollama, require_db, seeded_retrieval
) -> None:
    """Top-result similarity for an on-topic query exceeds 0.5."""
    results = await seeded_retrieval.retrieve(
        "software engineer in Wellington", top_k=1
    )

    assert len(results) == 1
    top = results[0]
    score = top.metadata.get("score")
    assert score is not None
    assert score > 0.5, f"expected cosine > 0.5, got {score:.3f}"


async def test_retrieval_grounded(require_ollama, require_db, seeded_retrieval) -> None:
    """Retrieved chunks for 'project deadline' contain related vocabulary."""
    results = await seeded_retrieval.retrieve("project deadline", top_k=3)

    contents = " ".join(r.page_content.lower() for r in results)
    assert any(term in contents for term in ("deadline", "phase", "week", "project"))


async def test_no_results_for_irrelevant_query(
    require_ollama, require_db, seeded_retrieval
) -> None:
    """An obviously off-topic query returns either no chunks or only low-score ones."""
    results = await seeded_retrieval.retrieve(
        "quantum chromodynamics gluon confinement lattice gauge", top_k=3
    )

    if not results:
        return
    for r in results:
        score = r.metadata.get("score")
        assert score is None or score < 0.5, (
            f"off-topic query should not match strongly; got score {score}"
        )


async def test_retrieval_service_reuses_embeddings_client_within_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RetrievalService calls in one loop should share the Ollama client."""
    import app.services.retrieval as retrieval_module
    from app.services.retrieval import RetrievalService

    created: list[FakeQueryEmbeddings] = []

    def fake_get_embeddings() -> FakeQueryEmbeddings:
        client = FakeQueryEmbeddings()
        created.append(client)
        return client

    monkeypatch.setattr(retrieval_module, "_embeddings_cache", WeakKeyDictionary())
    monkeypatch.setattr(retrieval_module, "get_embeddings", fake_get_embeddings)
    monkeypatch.setattr(
        retrieval_module,
        "AsyncSessionLocal",
        lambda: FakeRetrievalSession(),
    )

    await RetrievalService().retrieve("What does Robin build?", top_k=1)
    await RetrievalService().retrieve("What does Robin build?", top_k=1)

    assert len(created) == 1


def test_retrieval_service_does_not_share_embeddings_across_event_loops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ollama async clients must not leak across TestClient/pytest loop boundaries."""
    import app.services.retrieval as retrieval_module
    from app.services.retrieval import RetrievalService

    created: list[FakeQueryEmbeddings] = []

    def fake_get_embeddings() -> FakeQueryEmbeddings:
        client = FakeQueryEmbeddings()
        created.append(client)
        return client

    monkeypatch.setattr(retrieval_module, "_embeddings_cache", WeakKeyDictionary())
    monkeypatch.setattr(retrieval_module, "get_embeddings", fake_get_embeddings)
    monkeypatch.setattr(
        retrieval_module,
        "AsyncSessionLocal",
        lambda: FakeRetrievalSession(),
    )

    async def run_query() -> None:
        await RetrievalService().retrieve("What does Robin build?", top_k=1)

    asyncio.run(run_query())
    asyncio.run(run_query())

    assert len(created) == 2


def test_rows_to_documents_filters_below_similarity_threshold() -> None:
    """Low-similarity rows should be dropped before context reaches the LLM."""
    from app.services.retrieval import _rows_to_documents

    high = SimpleNamespace(
        content="Relevant",
        file_path="high.md",
        chunk_index=0,
        page_number=1,
        source_type="local",
    )
    low = SimpleNamespace(
        content="Irrelevant",
        file_path="low.md",
        chunk_index=0,
        page_number=1,
        source_type="local",
    )

    docs = _rows_to_documents([(high, 0.2), (low, 0.8)], min_score=0.5)

    assert [doc.metadata["file_path"] for doc in docs] == ["high.md"]
    assert docs[0].metadata["score"] == pytest.approx(0.8)


async def test_retrieve_embeds_query_and_maps_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """retrieve() should execute the vector query and map rows to documents."""
    import app.services.retrieval as retrieval_module
    from app.services.retrieval import RetrievalService

    monkeypatch.setattr(retrieval_module, "_embeddings_cache", WeakKeyDictionary())
    monkeypatch.setattr(retrieval_module, "get_embeddings", FakeQueryEmbeddings)
    monkeypatch.setattr(
        retrieval_module,
        "AsyncSessionLocal",
        lambda: FakeRetrievalSession(),
    )

    docs = await RetrievalService().retrieve("What does Robin build?", top_k=1)

    assert len(docs) == 1
    assert docs[0].page_content == "Robin builds local RAG"
    assert docs[0].metadata["score"] == pytest.approx(0.9)


async def test_retrieve_clamps_direct_top_k_to_at_least_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct service callers should not be able to send invalid LIMIT values."""
    import app.services.retrieval as retrieval_module
    from app.services.retrieval import RetrievalService

    monkeypatch.setattr(retrieval_module, "_embeddings_cache", WeakKeyDictionary())
    monkeypatch.setattr(retrieval_module, "get_embeddings", FakeQueryEmbeddings)
    monkeypatch.setattr(
        retrieval_module,
        "AsyncSessionLocal",
        lambda: CapturingRetrievalSession(),
    )

    await RetrievalService().retrieve("What does Robin build?", top_k=0)

    assert CapturingRetrievalSession.last_stmt._limit_clause.value == 1


async def test_retrieve_applies_similarity_threshold_in_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Weak nearest-neighbour rows should be filtered before leaving Postgres."""
    import app.services.retrieval as retrieval_module
    from app.services.retrieval import RetrievalService

    monkeypatch.setattr(retrieval_module, "_embeddings_cache", WeakKeyDictionary())
    monkeypatch.setattr(retrieval_module, "get_embeddings", FakeQueryEmbeddings)
    monkeypatch.setattr(retrieval_module.settings, "retrieval_min_score", 0.75)
    monkeypatch.setattr(
        retrieval_module,
        "AsyncSessionLocal",
        lambda: CapturingRetrievalSession(),
    )

    await RetrievalService().retrieve("What does Robin build?", top_k=3)

    compiled = str(CapturingRetrievalSession.last_stmt.compile())
    assert "WHERE" in compiled
    assert "embedding <=>" in compiled
    assert CapturingRetrievalSession.last_stmt._where_criteria


async def test_retrieve_can_scope_results_to_current_artifact_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Current-chat artifact lookup should use metadata filtering, not query text."""
    import app.services.retrieval as retrieval_module
    from app.services.retrieval import RetrievalService

    monkeypatch.setattr(retrieval_module, "_embeddings_cache", WeakKeyDictionary())
    monkeypatch.setattr(retrieval_module, "get_embeddings", FakeQueryEmbeddings)
    monkeypatch.setattr(
        retrieval_module,
        "AsyncSessionLocal",
        lambda: CapturingRetrievalSession(),
    )

    await RetrievalService().retrieve(
        "who is that person?",
        top_k=3,
        file_paths=["Kian Shivanna's OT FCA report.pdf"],
    )

    compiled = str(CapturingRetrievalSession.last_stmt.compile())
    assert "file_path" in compiled
    assert CapturingRetrievalSession.last_stmt._where_criteria
