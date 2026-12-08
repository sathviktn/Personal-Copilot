"""Tests for Phase 3 hybrid retrieval (vector + full-text, RRF-merged).

Personal corpora are full of exact identifiers (project names, acronyms,
filenames) where dense embeddings underperform. Hybrid search runs the
existing pgvector ranking AND a Postgres full-text ranking, then merges
them with Reciprocal Rank Fusion (Cormack et al., SIGIR 2009 — k=60).

These tests avoid Ollama entirely: chunks are inserted directly with
crafted 768-dim vectors and the query embedding is stubbed, so results
are deterministic. Only Postgres (``require_db``) is needed.
"""

import pytest
import pytest_asyncio

import app.services.retrieval as retrieval_module
from app.services.retrieval import RetrievalService, reciprocal_rank_fusion


def _unit_vec(axis: int) -> list[float]:
    """A 768-dim unit vector along one axis (orthogonal to other axes)."""
    vec = [0.0] * 768
    vec[axis] = 1.0
    return vec


# The stubbed query embedding: axis 0. A chunk with the same vector has
# cosine similarity 1.0; a chunk on axis 1 has similarity 0.0 (below the
# 0.5 retrieval floor) and is findable only via keyword match.
QUERY_VEC = _unit_vec(0)


class StubQueryEmbeddings:
    """Deterministic replacement for the Ollama query embedder."""

    async def aembed_query(self, question: str) -> list[float]:
        del question
        return QUERY_VEC


@pytest_asyncio.fixture()
async def hybrid_corpus(require_db, monkeypatch: pytest.MonkeyPatch):
    """Seed three chunks with known vectors and stub the query embedder."""
    from conftest import reset_chunks_table

    from app.core.database import AsyncSessionLocal, init_db
    from app.models.chunk import ChunkRecord

    await init_db()
    await reset_chunks_table()

    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    rows = [
        # Strong vector match, generic wording (no rare keyword).
        ChunkRecord(
            file_path="notes/semantic.md",
            page_number=1,
            chunk_index=0,
            source_type="local",
            namespace="raw",
            file_hash="a" * 64,
            indexed_at=now,
            content="Robin is building a local personal assistant application.",
            embedding=QUERY_VEC,
        ),
        # Weak vector match (orthogonal), but contains the rare exact
        # identifier the question will use.
        ChunkRecord(
            file_path="work/projects.md",
            page_number=1,
            chunk_index=0,
            source_type="local",
            namespace="raw",
            file_hash="b" * 64,
            indexed_at=now,
            content="Project ZEPHYR9 kickoff notes: budget approved in April.",
            embedding=_unit_vec(1),
        ),
        # Wiki-namespace chunk with the same rare identifier — used to
        # verify the namespace filter applies to the keyword leg too.
        ChunkRecord(
            file_path="wiki/projects.md",
            page_number=1,
            chunk_index=0,
            source_type="wiki",
            namespace="wiki",
            file_hash="c" * 64,
            indexed_at=now,
            content="Wiki page about ZEPHYR9 milestones and owners.",
            embedding=_unit_vec(2),
        ),
    ]
    async with AsyncSessionLocal() as session:
        session.add_all(rows)
        await session.commit()

    monkeypatch.setattr(
        retrieval_module,
        "_get_embeddings_for_running_loop",
        lambda: StubQueryEmbeddings(),
    )


async def test_keyword_match_surfaces_low_similarity_chunk(
    hybrid_corpus,
) -> None:
    """An exact-identifier question finds its chunk despite weak cosine sim."""
    docs = await RetrievalService().retrieve(
        "What is the budget status of ZEPHYR9?", top_k=5, namespace="raw"
    )

    paths = [doc.metadata["file_path"] for doc in docs]
    assert "work/projects.md" in paths


async def test_vector_only_misses_keyword_chunk_when_hybrid_disabled(
    hybrid_corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With hybrid off, the orthogonal keyword chunk stays invisible."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "hybrid_search_enabled", False)

    docs = await RetrievalService().retrieve(
        "What is the budget status of ZEPHYR9?", top_k=5, namespace="raw"
    )

    paths = [doc.metadata["file_path"] for doc in docs]
    assert "work/projects.md" not in paths


async def test_hybrid_keyword_leg_respects_namespace_filter(
    hybrid_corpus,
) -> None:
    """A raw-namespace search must not leak wiki chunks via keyword match."""
    docs = await RetrievalService().retrieve(
        "Tell me about ZEPHYR9", top_k=5, namespace="raw"
    )

    namespaces = {doc.metadata["namespace"] for doc in docs}
    assert namespaces <= {"raw"}


async def test_hybrid_still_returns_strong_vector_matches_first(
    hybrid_corpus,
) -> None:
    """A doc ranked #1 in BOTH legs outranks single-leg docs after fusion."""
    # "assistant application" matches notes/semantic.md's text AND its
    # vector is identical to the query — rank 1 in both rankings.
    docs = await RetrievalService().retrieve(
        "personal assistant application", top_k=5, namespace="raw"
    )

    assert docs, "expected at least the strong vector match"
    assert docs[0].metadata["file_path"] == "notes/semantic.md"


def test_reciprocal_rank_fusion_math() -> None:
    """RRF: score = sum over rankings of 1 / (k + rank), rank starting at 1."""
    fused = reciprocal_rank_fusion([["a", "b"], ["b", "c"]], k=60)

    # b: 1/62 + 1/61  >  a: 1/61  >  c: 1/62
    assert [key for key, _ in fused] == ["b", "a", "c"]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[1][1] == pytest.approx(1 / 61)
    assert fused[2][1] == pytest.approx(1 / 62)
