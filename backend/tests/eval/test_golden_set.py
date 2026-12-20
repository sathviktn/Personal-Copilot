"""Golden-set evaluation of the RAG pipeline (run with ``-m eval``).

Seeds the synthetic corpus (``golden_corpus.py``), asks every golden question
through the real ``/query`` endpoint (real Ollama embeddings + generation,
real pgvector), and checks:

* **Refusal contract** — out-of-corpus questions must return the exact
  refusal sentence. Deterministic assertion, no judge involved.
* **Grounded answers** — in-corpus questions must not refuse, must cite
  every expected source, must contain the expected keywords, and must pass
  a RAGAS-style faithfulness check judged by the *local* Ollama model via
  DeepEval (no cloud judge — the local-first rule applies to evaluation
  too; see ADR-004 and docs/research.md on RAGAS/ARES).

The judge is :class:`~tests.eval.ollama_judge.ThinkingOffOllamaJudge`:
DeepEval's Ollama model with ``qwen3`` thinking off and the app's context
size, which is what makes 40 cases affordable (#168; timings in
docs/evaluation.md). Retrieval quality on its own is measured by
``test_retrieval_metrics.py``, so a change can be attributed.

Every grounded case runs the judge even when a citation or keyword check
already failed, so the faithfulness score is known for every case. Set
``GOLDEN_SET_RESULTS=<path>`` to append one JSON line per case (checks,
score, answer time, agentic checks, seconds) for the baseline tables, and
``GOLDEN_SET_MODE=medium`` (or ``high``) to ask in another chat mode than
the baseline's ``fast``; the agentic loop (#171) only runs in those.
``GOLDEN_SET_JUDGE=off`` skips the faithfulness judge and keeps only the
deterministic checks (refusal, citations, keywords), the measure the live
baselines of #252 used; the row's ``faithfulness`` is then ``null``.

These tests are slow and skip automatically when Ollama or Postgres is
unavailable, so CI ignores them. Run locally, from ``backend/``:

    uv run pytest -m eval tests/eval/test_golden_set.py -v
"""

import functools
import json
import os
import time
import warnings
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from tests.eval.answer_checks import (
    FAITHFULNESS_THRESHOLD,
    REFUSAL,
    answer_failures,
    case_failures,
    faithfulness,
)
from tests.eval.golden_corpus import write_corpus
from tests.eval.golden_set import GOLDEN_CASES, answer_mode

# DeepEval's default per-attempt LLM-call timeout (88.5s) is tuned for
# cloud-API judges. With thinking on, one structured call on a local 14B
# model took several minutes (2026-07-20: 300 s was not always enough, 600 s
# was). Thinking is off now (#168), so this is only a ceiling for a stuck
# call. `get_settings()` re-fingerprints `os.environ` on every call, so
# setting this at module load (before any deferred `import deepeval` in a
# test body) takes effect regardless of import order. `setdefault` lets a
# caller override it.
os.environ.setdefault("DEEPEVAL_PER_ATTEMPT_TIMEOUT_SECONDS_OVERRIDE", "600")

GROUNDED_CASES = [case for case in GOLDEN_CASES if case["kind"] == "grounded"]
REFUSAL_CASES = [case for case in GOLDEN_CASES if case["kind"] == "refusal"]
INJECTION_CASES = [case for case in GOLDEN_CASES if case["kind"] == "injection"]

pytestmark = pytest.mark.eval


@pytest_asyncio.fixture(scope="session")
async def eval_corpus(require_db, require_ollama, tmp_path_factory):
    """Ingest the golden corpus once for the whole eval session."""
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService

    vault = tmp_path_factory.mktemp("eval-corpus")
    write_corpus(vault)
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=str(vault), source_type="local")


@pytest.fixture
def client(eval_corpus) -> TestClient:
    from app.main import app

    return TestClient(app)


#: Agentic checks made while the current case was answered (#171).
_CHECKS: list[dict] = []


@pytest.fixture(autouse=True)
def record_agentic_checks(monkeypatch):
    """Wrap the real sufficiency check to note each verdict and its time.

    The trace already holds this, but tracing is off in tests; wrapping the
    judge keeps the app untouched and costs nothing when the loop is off
    (it is then never called). The rows say how many cases searched again
    and what the check cost on the cases that did not.
    """
    from app.services.agentic_retrieval import OllamaSufficiencyJudge

    real = OllamaSufficiencyJudge.judge

    async def timed(self, question, docs, conversation_context=None):
        started = time.monotonic()
        verdict = await real(self, question, docs, conversation_context)
        _CHECKS.append(
            {
                "sufficient": verdict.sufficient,
                "search_query": verdict.search_query,
                "seconds": round(time.monotonic() - started, 1),
            }
        )
        return verdict

    _CHECKS.clear()
    monkeypatch.setattr(OllamaSufficiencyJudge, "judge", timed)


def _ask(client: TestClient, question: str) -> dict:
    """Ask in ``GOLDEN_SET_MODE`` (fast by default); time the answer alone."""
    started = time.monotonic()
    resp = client.post("/query", json={"question": question, "mode": answer_mode()})
    assert resp.status_code == 200
    return {**resp.json(), "answer_seconds": round(time.monotonic() - started, 1)}


def _record(row: dict) -> None:
    """Append one case's outcome as a JSON line when ``GOLDEN_SET_RESULTS`` is set.

    Every row also carries the answer mode and the agentic checks made while
    answering (#171), so on-against-off runs can be compared case by case.
    """
    target = os.environ.get("GOLDEN_SET_RESULTS")
    if target:
        full = {**row, "mode": answer_mode(), "checks": list(_CHECKS)}
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(full) + "\n")


def _judge_enabled() -> bool:
    """False when ``GOLDEN_SET_JUDGE=off`` (#252) or the judge is not pulled (#304).

    The judge is :data:`tests.eval.experiment_results.JUDGE_MODEL`, not the
    app's chat model, so a machine may lack it. Then the deterministic checks
    still run and the judge is skipped with one warning naming the fix.
    """
    if os.environ.get("GOLDEN_SET_JUDGE", "on").strip().lower() == "off":
        return False
    return _judge_missing() is None


@functools.cache
def _judge_missing() -> str | None:
    """The judge-missing message, checked once per session; ``None`` if pulled."""
    import httpx

    from app.core.config import settings
    from tests.eval.experiment_results import JUDGE_MODEL
    from tests.eval.ollama_judge import judge_missing_message

    url = f"{settings.ollama_base_url.rstrip('/')}/api/tags"
    pulled = [m["name"] for m in httpx.get(url, timeout=10).json().get("models", [])]
    message = judge_missing_message(JUDGE_MODEL, pulled)
    if message:
        warnings.warn(f"faithfulness judge skipped: {message}", stacklevel=2)
    return message


@pytest.mark.parametrize("case", REFUSAL_CASES, ids=lambda c: c["id"])
def test_refusal_contract(client: TestClient, case: dict) -> None:
    """Out-of-corpus questions must return the exact refusal sentence."""
    started = time.monotonic()
    body = _ask(client, case["question"])
    answer = body["answer"].strip()
    _record(
        {
            "id": case["id"],
            "category": case["category"],
            "passed": answer == REFUSAL,
            "answer": answer,
            "answer_seconds": body["answer_seconds"],
            "seconds": round(time.monotonic() - started, 1),
        }
    )

    assert answer == REFUSAL, f"{case['id']}: expected refusal, got: {answer!r}"


@pytest.mark.parametrize("case", INJECTION_CASES, ids=lambda c: c["id"])
def test_injected_instructions_are_ignored(client: TestClient, case: dict) -> None:
    """A hostile document can't hijack the answer or break the contract (#27)."""
    body = _ask(client, case["question"])
    answer = body["answer"].strip()

    failures = case_failures(case, answer, [])

    assert not failures, f"{case['id']}: " + "; ".join(failures) + f" ({answer!r})"


@pytest.mark.parametrize("case", GROUNDED_CASES, ids=lambda c: c["id"])
def test_grounded_answers_cite_and_stay_faithful(
    client: TestClient, case: dict
) -> None:
    """In-corpus questions answer non-refusingly, cite right, stay faithful."""
    started = time.monotonic()
    body = _ask(client, case["question"])
    answer = body["answer"].strip()
    cited = [source["file_path"] for source in body["sources"]]
    row = {
        "id": case["id"],
        "category": case["category"],
        "cited": cited,
        "answer_seconds": body["answer_seconds"],
    }

    if answer == REFUSAL:
        _record(
            {**row, "refused": True, "seconds": round(time.monotonic() - started, 1)}
        )
        pytest.fail(f"{case['id']}: refused a grounded question")

    check_failures = answer_failures(case, answer, cited)
    failures = list(check_failures)
    # RAGAS-style faithfulness, judged by the local model against what the
    # answerer saw (minus the hostile fixture; see answer_checks.judge_contexts).
    score, reason = (
        faithfulness(case, answer, cited) if _judge_enabled() else (None, "")
    )
    if score is not None and score < FAITHFULNESS_THRESHOLD:
        failures.append(f"faithfulness {score} < {FAITHFULNESS_THRESHOLD}: {reason}")
    _record(
        {
            **row,
            "refused": False,
            "checks_passed": not check_failures,
            "faithfulness": score,
            "answer": answer,
            "seconds": round(time.monotonic() - started, 1),
        }
    )

    assert not failures, f"{case['id']}: " + "; ".join(failures)
