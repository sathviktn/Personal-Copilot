"""Tests for pgvector-backed semantic retrieval.

Requires a running Postgres + pgvector and Ollama (for embedding the
query). The seeded_retrieval fixture ingests a known document into a
clean test database, then hands tests a RetrievalService instance.
"""

from pathlib import Path

import pytest_asyncio


@pytest_asyncio.fixture
async def seeded_retrieval():
    """Ingest a known document into a clean test DB and yield a retriever."""
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService  # noqa: I001
    from app.services.retrieval import RetrievalService

    vault = Path(__file__).resolve().parents[2] / "workspace"
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=vault, source_type="local")
    return RetrievalService()


async def test_retrieval_returns_chunks(
    require_ollama, require_db, seeded_retrieval
) -> None:
    """A meaningful query returns at least one chunk."""
    results = await seeded_retrieval.retrieve("What are Sat's skills?", top_k=5)

    assert isinstance(results, list)
    assert len(results) >= 1


async def test_retrieval_top_k(require_ollama, require_db, seeded_retrieval) -> None:
    """top_k caps the number of returned chunks."""
    results = await seeded_retrieval.retrieve("Sat", top_k=3)

    assert len(results) <= 3


async def test_retrieval_cosine_similarity(
    require_ollama, require_db, seeded_retrieval
) -> None:
    """Top-result similarity for an on-topic query exceeds 0.5."""
    results = await seeded_retrieval.retrieve("software engineer in Melbourne", top_k=1)

    assert len(results) == 1
    top = results[0]
    score = top.metadata.get("score")
    assert score is not None
    assert score > 0.5, f"expected cosine > 0.5, got {score:.3f}"


async def test_retrieval_grounded(
    require_ollama, require_db, seeded_retrieval
) -> None:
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
