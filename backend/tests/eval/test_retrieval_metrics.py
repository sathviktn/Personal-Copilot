"""Retrieval metrics on the golden set with real embeddings (``-m eval``, #168).

Why a tier of its own: the slow tier's verdict mixes three things —
retrieval, the answer model and the judge — so when a retrieval change
(#169 contextual retrieval, #170 reranking) moves it, nobody can say which
part moved. This tier measures retrieval alone: it ingests the golden corpus
with the real ``nomic-embed-text`` embeddings, calls ``RetrievalService``
exactly as the raw tier of ``RagService`` does, and scores top-1 / top-5 /
MRR per category (``retrieval_metrics.py``). It needs Ollama for embeddings
only, never loads the chat model, and takes about a minute, so a flag can be
compared on against off many times while the slow tier runs once at the end.

It is a report, not a gate: it asserts that every case was measured, never a
threshold, because a baseline with misses is the point (#168).

Output: the table is printed, and ``RETRIEVAL_METRICS_JSON=<path>`` writes the
full report (settings, summary, every case's ranking) for
``python -m tests.eval.retrieval_metrics diff``. From ``backend/``:

    RETRIEVAL_METRICS_JSON=off.json uv run pytest -m eval \\
        tests/eval/test_retrieval_metrics.py -s

``make eval-retrieval-compare FLAG=<SETTING>`` runs it with the flag off and
on and prints the diff (docs/evaluation.md).
"""

import json
import os
from datetime import date
from pathlib import Path

import pytest
import pytest_asyncio

from tests.eval import retrieval_metrics as rm
from tests.eval.golden_corpus import write_corpus
from tests.eval.golden_set import GOLDEN_CASES

pytestmark = pytest.mark.eval

MEASURED_CASES = [case for case in GOLDEN_CASES if case.get("expected_sources")]

# Chunks fetched per question before collapsing to files. The "high" answer
# mode's budget, so a file ranking deep enough for top-5 is always possible
# without retrieving more than the app ever does.
CANDIDATE_CHUNKS = 20


@pytest_asyncio.fixture(scope="session")
async def retrieval_corpus(require_db, require_ollama, tmp_path_factory) -> None:
    """Ingest the golden corpus with real embeddings, once per session."""
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService

    vault = tmp_path_factory.mktemp("retrieval-corpus")
    write_corpus(vault)
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=str(vault), source_type="local")


def _run_settings() -> dict:
    """The settings a retrieval comparison must hold fixed or name as changed."""
    from app.core.config import settings

    return {
        "date": date.today().isoformat(),
        "embed_model": settings.embed_model,
        "hybrid_search_enabled": settings.hybrid_search_enabled,
        "hyde_enabled": settings.hyde_enabled,  # not applied here: needs the LLM
        "rrf_k": settings.rrf_k,
        "retrieval_min_score": settings.retrieval_min_score,
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        "candidate_chunks": CANDIDATE_CHUNKS,
        "top_n": rm.TOP_N,
    }


async def test_retrieval_metrics_report(retrieval_corpus, capsys) -> None:
    """Score every case with an expected source; print and optionally save."""
    from app.services.retrieval import RetrievalService

    retriever = RetrievalService()
    results = []
    for case in MEASURED_CASES:
        docs = await retriever.retrieve(
            case["question"], top_k=CANDIDATE_CHUNKS, namespace="raw"
        )
        results.append(rm.score_case(case, docs))
    report = rm.build_report(results, meta=_run_settings())

    with capsys.disabled():
        print("\n" + rm.format_table(report))
        for key, label in (("top1", "top-1"), ("chunk_top1", "chunk@1")):
            misses = [c["id"] for c in report["cases"] if not c[key]]
            print(f"{label} misses: {', '.join(misses) or 'none'}")
    if target := os.environ.get("RETRIEVAL_METRICS_JSON"):
        Path(target).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    assert len(results) == len(MEASURED_CASES)


# The "fast" answer mode's budget: the passages a real answer would cite from.
ANSWER_CHUNKS = 5


async def test_citation_report(retrieval_corpus, capsys) -> None:
    """Citation recall and extra files per category, before and after #234.

    For each case the fast mode's raw context is retrieved and turned into
    citations twice: by the score-only rule of #157 (no answer given) and
    by the answer-aware rule, given :func:`rm.reference_answer`. Both tables
    are printed; nothing is asserted beyond every case being measured.
    """
    from app.services.citations import citations_from_documents
    from app.services.retrieval import RetrievalService

    retriever = RetrievalService()
    rows: dict[str, list[dict]] = {"score only (#157)": [], "answer-aware (#234)": []}
    for case in MEASURED_CASES:
        docs = await retriever.retrieve(
            case["question"], top_k=ANSWER_CHUNKS, namespace="raw"
        )
        answer = rm.reference_answer(case)
        for label, sources in (
            ("score only (#157)", citations_from_documents(docs)),
            (
                "answer-aware (#234)",
                citations_from_documents(
                    docs, answer=answer, question=case["question"]
                ),
            ),
        ):
            cited = [s.file_path for s in sources]
            hits, extras = rm.citation_score(case["expected_sources"], cited)
            rows[label].append(
                {
                    "category": case["category"],
                    "expected": len(set(case["expected_sources"])),
                    "hits": hits,
                    "extras": extras,
                    "id": case["id"],
                }
            )

    with capsys.disabled():
        for label, measured in rows.items():
            print(f"\nCitations, {label}:")
            print(rm.format_citation_table(rm.summarise_citations(measured)))
            short = [r["id"] for r in measured if r["hits"] < r["expected"]]
            print(f"missing a citation: {', '.join(short) or 'none'}")
    assert all(len(measured) == len(MEASURED_CASES) for measured in rows.values())
