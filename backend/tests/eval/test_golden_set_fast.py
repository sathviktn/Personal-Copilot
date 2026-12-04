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
"""

import hashlib
import math
import re

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from langchain_core.documents import Document

from tests.eval.golden_set import GOLDEN_CASES
from tests.eval.test_golden_set import _eval_corpus_files

GROUNDED_CASES = [case for case in GOLDEN_CASES if case["kind"] == "grounded"]
REFUSAL_CASES = [case for case in GOLDEN_CASES if case["kind"] == "refusal"]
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
        for relative_path, content in _eval_corpus_files().items():
            target = vault / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        await reset_chunks_table()
        await IngestService().ingest_folder(folder_path=str(vault), source_type="local")
    finally:
        ingestion_module.get_embeddings = original_get
        retrieval_module._embeddings_cache.clear()


@pytest.fixture
def fast_client(fast_corpus, monkeypatch: pytest.MonkeyPatch):
    """``/query`` wired to the stubs; yields (client, answerer) for assertions."""
    import app.api.query as query_module
    import app.services.retrieval as retrieval_module
    from app.main import app

    answerer = KeywordAnswerer()
    monkeypatch.setattr(
        query_module, "OllamaAnswerer", lambda chat_model=None: answerer
    )
    monkeypatch.setattr(
        retrieval_module, "_get_embeddings_for_running_loop", lambda: HashEmbeddings()
    )
    return TestClient(app), answerer


def _ask(client: TestClient, question: str) -> dict:
    resp = client.post("/query", json={"question": question, "mode": "fast"})
    assert resp.status_code == 200
    return resp.json()


@pytest.mark.parametrize("case", GROUNDED_CASES, ids=lambda c: c["id"])
def test_grounded_question_retrieves_expected_source(fast_client, case: dict):
    """Retrieval ranks the file the golden case was written against first.

    "Somewhere in the citations" is too weak: with a three-file corpus a
    second file often rides along (e.g. anything mentioning "Sat" pulls
    in the profile). Top rank is the property hybrid RRF must deliver.
    """
    client, answerer = fast_client
    body = _ask(client, case["question"])

    cited = [s["file_path"] for s in body["sources"]]
    assert cited, f"{case['id']}: no sources retrieved"
    assert cited[0] == case["expected_source"], (
        f"{case['id']}: expected {case['expected_source']} ranked first, got {cited}"
    )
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

    corpus = slow._eval_corpus_files()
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
