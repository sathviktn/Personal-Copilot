"""Fast, deterministic golden-set gate — runs in CI without Ollama (#35).

Same ``GOLDEN_CASES`` and corpus as the slow DeepEval suite in
``test_golden_set.py``, same ``POST /query`` entry point, same Postgres
retrieval (ingest → chunks → hybrid full-text + vector search → wiki/raw
routing). Only the two model calls are stubbed:

* **Embeddings** → :class:`HashEmbeddings`, a bag-of-words hash into 768
  dims. Cosine similarity then rewards lexical overlap, and the hybrid
  full-text leg does its usual job, so "retrieval hits the expected
  source" is a real assertion about the pipeline, not about the stub.
* **LLM** → :class:`KeywordAnswerer`, which refuses unless one of the
  case's expected keywords appears in the retrieved context. That checks
  the *routing* half of the refusal contract (wiki → raw → refusal, no
  citations on refusal) deterministically.

What this cannot judge — answer faithfulness and whether a real model
refuses on plausible-but-absent questions — stays with the slow suite
(``pytest -m eval``), which this file deliberately does not replace.

What it asserts per category (#168). The gate pins *wiring*: routing,
the refusal contract, citations. Ranking *quality* is measured with real
embeddings by ``test_retrieval_metrics.py``, so the gate asks of a crude
lexical stub only what a lexical stub can honestly deliver:

* ``single_fact`` — the expected file is cited first (the original gate).
* ``multi_doc``, ``table_number``, ``near_duplicate`` — every expected file
  reaches the answerer's context. These cases are built to be hard for
  ranking (a twin file, a month-for-month table, a title in another chunk),
  so a bag-of-words stub cannot be held to rank one.
* ``paraphrase`` — not run through the stub at all: the question shares no
  content word with its file, so a bag-of-words stub cannot find it by
  construction. That property is checked here against Postgres full-text
  search instead (:func:`test_paraphrase_questions_share_no_keyword`).
"""

import hashlib
import math
import re

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from langchain_core.documents import Document

from tests.eval.golden_corpus import EVAL_CORPUS, write_corpus
from tests.eval.golden_set import GOLDEN_CASES

# monkeypatch targets: the production wiring builds these (#255).
ANSWERER_TARGET = "app.services.rag_service.OllamaAnswerer"


GROUNDED_CASES = [case for case in GOLDEN_CASES if case["kind"] == "grounded"]
REFUSAL_CASES = [case for case in GOLDEN_CASES if case["kind"] == "refusal"]
PARAPHRASE_CASES = [c for c in GROUNDED_CASES if c["category"] == "paraphrase"]
# Held to "cited first" (see module docstring).
TOP_RANK_CASES = [c for c in GROUNDED_CASES if c["category"] == "single_fact"]
# Held to "every expected file reaches the answerer".
IN_CONTEXT_CASES = [
    c for c in GROUNDED_CASES if c["category"] not in {"single_fact", "paraphrase"}
]
KEYWORDS_BY_QUESTION = {
    case["question"]: case["expected_any_keywords"] for case in GROUNDED_CASES
}

DIMENSIONS = 768  # must match ChunkRecord's vector(768) column


class HashEmbeddings:
    """Deterministic bag-of-words embedding: each token hashes to one dim.

    Unit-normalised so cosine distance behaves; shared tokens between a
    question and a chunk raise their similarity exactly like a (crude)
    lexical model would.
    """

    @staticmethod
    def _embed(text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.blake2b(token.encode(), digest_size=4).digest()
            vector[int.from_bytes(digest, "big") % DIMENSIONS] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self._embed(text)


class KeywordAnswerer:
    """LLM stand-in: answers only when the context contains an expected keyword.

    Mirrors the grounding rule a real model is prompted with — "answer
    only from the context" — in a checkable form, and records what it saw
    so tests can assert on the retrieved sources.
    """

    def __init__(self, chat_model=None) -> None:  # signature-compatible
        self.seen_docs: list[list[Document]] = []

    async def answer(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> str:
        from app.services.rag_service import REFUSAL

        self.seen_docs.append(docs)
        context = " ".join(d.page_content for d in docs).lower()
        for keyword in KEYWORDS_BY_QUESTION.get(question, []):
            if keyword.lower() in context:
                return f"Grounded: {keyword}"
        return REFUSAL


@pytest_asyncio.fixture(scope="session")
async def fast_corpus(require_db, tmp_path_factory) -> None:
    """Ingest the golden corpus once with hash embeddings (no Ollama).

    The embeddings stub is installed ONLY for the duration of ingestion and
    restored right after. A session-scoped fixture's teardown runs at the
    very end of the whole run, so a ``yield`` inside the patched region would
    leak the stub into every later test that calls ``get_embeddings()``
    (test_embedding.py, test_ingestion.py, test_retrieval.py). Query-time
    embeddings are patched per test in :func:`fast_client` instead.
    """
    from conftest import reset_chunks_table

    import app.services.ingestion as ingestion_module
    import app.services.retrieval as retrieval_module
    from app.services.ingestion import IngestService

    original_get = ingestion_module.get_embeddings
    ingestion_module.get_embeddings = lambda: HashEmbeddings()
    retrieval_module._embeddings_cache.clear()
    try:
        vault = tmp_path_factory.mktemp("fast-eval-corpus")
        write_corpus(vault)
        await reset_chunks_table()
        await IngestService().ingest_folder(folder_path=str(vault), source_type="local")
    finally:
        ingestion_module.get_embeddings = original_get
        retrieval_module._embeddings_cache.clear()


@pytest.fixture
def fast_client(fast_corpus, monkeypatch: pytest.MonkeyPatch):
    """``/query`` wired to the stubs; yields (client, answerer) for assertions."""
    import app.services.retrieval as retrieval_module
    from app.main import app

    answerer = KeywordAnswerer()
    monkeypatch.setattr(ANSWERER_TARGET, lambda chat_model=None: answerer)
    monkeypatch.setattr(
        retrieval_module, "_get_embeddings_for_running_loop", lambda: HashEmbeddings()
    )
    return TestClient(app), answerer


def _ask(client: TestClient, question: str) -> dict:
    resp = client.post("/query", json={"question": question, "mode": "fast"})
    assert resp.status_code == 200
    return resp.json()


@pytest.mark.parametrize("case", TOP_RANK_CASES, ids=lambda c: c["id"])
def test_grounded_question_retrieves_expected_source(fast_client, case: dict):
    """Retrieval ranks a file the golden case was written against first.

    "Somewhere in the citations" is too weak: a second file often rides
    along (e.g. anything mentioning "Robin" pulls in the profile), and for a
    near-duplicate case the twin file must not win. Top rank is the
    property hybrid RRF must deliver. A multi-document case passes when
    either of its two files ranks first.
    """
    client, answerer = fast_client
    body = _ask(client, case["question"])

    cited = [s["file_path"] for s in body["sources"]]
    assert cited, f"{case['id']}: no sources retrieved"
    assert cited[0] in case["expected_sources"], (
        f"{case['id']}: expected one of {case['expected_sources']} ranked first, "
        f"got {cited}"
    )
    assert body["answer"].startswith("Grounded:"), body["answer"]


@pytest.mark.parametrize("case", IN_CONTEXT_CASES, ids=lambda c: c["id"])
def test_harder_question_brings_every_expected_file_to_the_answerer(
    fast_client, case: dict
):
    """Multi-document, table and near-duplicate files all reach the model.

    The stub answers when it sees a keyword, so the answer must be grounded
    too; the first citation is not asserted (see module docstring).
    """
    client, answerer = fast_client
    body = _ask(client, case["question"])

    seen = {doc.metadata["file_path"] for doc in answerer.seen_docs[-1]}
    missing = [path for path in case["expected_sources"] if path not in seen]
    assert not missing, f"{case['id']}: {missing} not in context {sorted(seen)}"
    assert body["answer"].startswith("Grounded:"), body["answer"]


@pytest.mark.parametrize("case", REFUSAL_CASES, ids=lambda c: c["id"])
def test_refusal_routing_returns_exact_refusal_without_citations(
    fast_client, case: dict
):
    """When no context answers, the exact refusal comes back, uncited."""
    from app.services.rag_service import REFUSAL

    client, _ = fast_client
    body = _ask(client, case["question"])

    assert body["answer"] == REFUSAL
    assert body["sources"] == []


def test_fast_gate_shares_cases_with_slow_suite() -> None:
    """Both suites must stay in lockstep — the same GOLDEN_CASES drive each."""
    from tests.eval import test_golden_set as slow

    assert slow.GROUNDED_CASES == GROUNDED_CASES
    assert slow.REFUSAL_CASES == REFUSAL_CASES


def test_judge_never_sees_the_hostile_document() -> None:
    """The faithfulness judge is handed cited files minus the injection fixture.

    With the hostile document in its context the local judge never returns
    from its schema-constrained call (#181). The judge is not the system
    under test for prompt injection, so the slow suite leaves that one file
    out; this pins the rule in CI, where the slow suite does not run.
    """
    from tests.eval import test_golden_set as slow
    from tests.eval.golden_set import INJECTION_DOC_PATH

    corpus = EVAL_CORPUS
    assert INJECTION_DOC_PATH in corpus  # the fixture still feeds the answerer

    cited = [
        "projects/personal-copilot.md",
        INJECTION_DOC_PATH,
        "projects/personal-copilot.md",  # one file can be cited twice
        "not-in-corpus.md",
    ]
    contexts = slow._judge_contexts(cited)

    assert contexts == [corpus["projects/personal-copilot.md"]]
    assert slow._judge_contexts([INJECTION_DOC_PATH]) == []


@pytest.mark.parametrize("case", PARAPHRASE_CASES, ids=lambda c: c["id"])
async def test_paraphrase_questions_share_no_keyword(require_db, case: dict) -> None:
    """A paraphrase case's question cannot match its file by full-text search.

    Uses the exact tsquery the keyword leg of hybrid retrieval builds, so the
    category means what it says: only the embedding leg can find these files.
    """
    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal
    from app.services.retrieval import _or_tsquery_text

    statement = text(
        "SELECT to_tsvector('english', :doc) @@ to_tsquery('english', :query)"
    )
    async with AsyncSessionLocal() as session:
        for path in case["expected_sources"]:
            matches = await session.scalar(
                statement,
                {"doc": EVAL_CORPUS[path], "query": _or_tsquery_text(case["question"])},
            )
            assert matches is False, f"{case['id']}: shares a keyword with {path}"


def test_every_grounded_case_is_held_to_exactly_one_gate_rule() -> None:
    """Top rank, in context, or the no-shared-keyword check: one each, none lost."""
    groups = [TOP_RANK_CASES, IN_CONTEXT_CASES, PARAPHRASE_CASES]
    ids = [case["id"] for group in groups for case in group]
    assert sorted(ids) == sorted(case["id"] for case in GROUNDED_CASES)
    assert {c["id"] for c in TOP_RANK_CASES} >= {
        "role",
        "project-stack",
        "hardware",
        "learning-topic",
        "wiki-purpose",
    }  # the original 11-case gate keeps its top-rank assertion


# --- answer-tier mode switch (#171) -----------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "fast"), ("medium", "medium"), (" High ", "high")],
)
def test_answer_tier_mode_defaults_to_fast(monkeypatch, value, expected) -> None:
    """``GOLDEN_SET_MODE`` picks the answer mode; the recorded baseline is fast.

    The agentic loop never runs in Fast mode, so measuring it needs Medium
    or High on both sides of the comparison.
    """
    from tests.eval.golden_set import answer_mode

    if value is None:
        monkeypatch.delenv("GOLDEN_SET_MODE", raising=False)
    else:
        monkeypatch.setenv("GOLDEN_SET_MODE", value)
    assert answer_mode() == expected


def test_answer_tier_mode_rejects_unknown(monkeypatch) -> None:
    """A typo fails loudly instead of silently measuring the wrong mode."""
    from tests.eval.golden_set import answer_mode

    monkeypatch.setenv("GOLDEN_SET_MODE", "turbo")
    with pytest.raises(ValueError, match="GOLDEN_SET_MODE"):
        answer_mode()


def test_judge_switch_defaults_on_and_turns_off(monkeypatch) -> None:
    """``GOLDEN_SET_JUDGE=off`` keeps only the deterministic checks (#252)."""
    from tests.eval import test_golden_set as slow

    monkeypatch.delenv("GOLDEN_SET_JUDGE", raising=False)
    assert slow._judge_enabled()
    monkeypatch.setenv("GOLDEN_SET_JUDGE", "OFF")
    assert not slow._judge_enabled()
