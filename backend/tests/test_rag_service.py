"""Unit tests for wiki-first RAG routing.

These tests use fake retrievers and answer generators. They pin the
control flow without requiring Ollama or pgvector.
"""

from langchain_core.documents import Document


class FakeRetriever:
    """Retriever fake that records namespace requests."""

    def __init__(self, docs_by_namespace: dict[str, list[Document]]) -> None:
        self.docs_by_namespace = docs_by_namespace
        self.calls: list[str] = []

    async def retrieve(
        self,
        question: str,
        top_k: int = 5,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        del question, top_k, file_paths
        key = namespace or "raw"
        self.calls.append(key)
        return self.docs_by_namespace.get(key, [])


class FakeAnswerer:
    """Answer fake returning configured responses per call."""

    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.calls: list[list[Document]] = []

    async def answer(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> str:
        del question, mode, conversation_context
        self.calls.append(docs)
        return self.answers.pop(0)


async def test_rag_service_uses_wiki_context_first() -> None:
    """When wiki answers, raw chunks are not queried."""
    from app.services.rag_service import REFUSAL, RagService

    wiki_doc = Document(
        page_content="Wiki answer",
        metadata={"file_path": "wiki/profile.md", "namespace": "wiki"},
    )
    service = RagService(
        retriever=FakeRetriever({"wiki": [wiki_doc]}),
        answerer=FakeAnswerer(["Sat builds Personal Copilot."]),
        refusal=REFUSAL,
    )

    response = await service.query("What does Sat build?", top_k=5)

    assert response.answer == "Sat builds Personal Copilot."
    assert response.sources[0].namespace == "wiki"
    assert service.retriever.calls == ["wiki"]


class FakeHyde:
    """Hypothetical-document generator fake."""

    def __init__(self, passage: str | Exception = "hypothetical passage") -> None:
        self.passage = passage
        self.calls: list[str] = []

    async def generate(self, question: str) -> str:
        self.calls.append(question)
        if isinstance(self.passage, Exception):
            raise self.passage
        return self.passage


class RecordingRetriever(FakeRetriever):
    """FakeRetriever that also records the query text it was given."""

    def __init__(self, docs_by_namespace) -> None:
        super().__init__(docs_by_namespace)
        self.queries: list[str] = []

    async def retrieve(self, question, top_k=5, namespace=None, file_paths=None):
        self.queries.append(question)
        return await super().retrieve(question, top_k, namespace, file_paths)


async def test_hyde_disabled_by_default_uses_raw_question() -> None:
    """With HYDE off (the default), retrieval embeds the question itself."""
    from app.services.rag_service import REFUSAL, RagService

    doc = Document(
        page_content="ctx", metadata={"file_path": "a.md", "namespace": "wiki"}
    )
    retriever = RecordingRetriever({"wiki": [doc]})
    hyde = FakeHyde()
    service = RagService(
        retriever=retriever,
        answerer=FakeAnswerer(["answer"]),
        refusal=REFUSAL,
        hyde=hyde,
    )

    await service.query("What does Sat build?", top_k=5)

    assert hyde.calls == []
    assert retriever.queries == ["What does Sat build?"]


async def test_hyde_enabled_embeds_hypothetical_passage(
    monkeypatch,
) -> None:
    """With HYDE on, retrieval embeds the generated passage, not the question."""
    from app.core.config import settings
    from app.services.rag_service import REFUSAL, RagService

    monkeypatch.setattr(settings, "hyde_enabled", True)
    doc = Document(
        page_content="ctx", metadata={"file_path": "a.md", "namespace": "wiki"}
    )
    retriever = RecordingRetriever({"wiki": [doc]})
    hyde = FakeHyde(passage="Sat builds Personal Copilot, a local RAG app.")
    service = RagService(
        retriever=retriever,
        answerer=FakeAnswerer(["answer"]),
        refusal=REFUSAL,
        hyde=hyde,
    )

    await service.query("What does Sat build?", top_k=5)

    assert hyde.calls == ["What does Sat build?"]
    assert retriever.queries == ["Sat builds Personal Copilot, a local RAG app."]


async def test_hyde_failure_falls_back_to_raw_question(monkeypatch) -> None:
    """A HyDE generation error degrades to plain retrieval, never a 500."""
    from app.core.config import settings
    from app.services.rag_service import REFUSAL, RagService

    monkeypatch.setattr(settings, "hyde_enabled", True)
    doc = Document(
        page_content="ctx", metadata={"file_path": "a.md", "namespace": "wiki"}
    )
    retriever = RecordingRetriever({"wiki": [doc]})
    service = RagService(
        retriever=retriever,
        answerer=FakeAnswerer(["answer"]),
        refusal=REFUSAL,
        hyde=FakeHyde(passage=ConnectionError("ollama busy")),
    )

    await service.query("What does Sat build?", top_k=5)

    assert retriever.queries == ["What does Sat build?"]


async def test_rag_service_falls_back_to_raw_when_wiki_refuses() -> None:
    """The exact refusal sentence from wiki triggers raw fallback."""
    from app.services.rag_service import REFUSAL, RagService

    wiki_doc = Document(
        page_content="Wiki does not know",
        metadata={"file_path": "wiki/index.md", "namespace": "wiki"},
    )
    raw_doc = Document(
        page_content="Raw source says Sat builds local AI.",
        metadata={"file_path": "about-me/bio.md", "namespace": "raw"},
    )
    service = RagService(
        retriever=FakeRetriever({"wiki": [wiki_doc], "raw": [raw_doc]}),
        answerer=FakeAnswerer([REFUSAL, "Sat builds local AI."]),
        refusal=REFUSAL,
    )

    response = await service.query("What does Sat build?", top_k=5)

    assert response.answer == "Sat builds local AI."
    assert response.sources[0].namespace == "raw"
    assert service.retriever.calls == ["wiki", "raw"]


async def test_raw_refusal_returns_no_sources() -> None:
    """A refusal must not carry citations, even when chunks were retrieved (#13).

    Reproduces the live audit case: an off-topic question pulled one weakly
    related chunk (score above RETRIEVAL_MIN_SCORE), the model correctly
    refused, but the response still listed that chunk as a source — so the
    UI rendered a SourceCard under "I don't have that information".
    """
    from app.services.rag_service import REFUSAL, RagService

    raw_doc = Document(
        page_content="Project Falcon launches in March.",
        metadata={"file_path": "work/project-falcon.md", "namespace": "raw"},
    )
    service = RagService(
        retriever=FakeRetriever({"raw": [raw_doc]}),
        answerer=FakeAnswerer([f"{REFUSAL}\n"]),  # models often add whitespace
        refusal=REFUSAL,
    )

    response = await service.query("What is the capital of France?", top_k=5)

    assert response.answer == REFUSAL
    assert response.sources == []


async def test_wiki_and_raw_refusal_returns_no_sources() -> None:
    """When both layers refuse, the final answer is a clean, uncited refusal."""
    from app.services.rag_service import REFUSAL, RagService

    wiki_doc = Document(
        page_content="Wiki index",
        metadata={"file_path": "wiki/index.md", "namespace": "wiki"},
    )
    raw_doc = Document(
        page_content="Unrelated notes",
        metadata={"file_path": "notes/misc.md", "namespace": "raw"},
    )
    service = RagService(
        retriever=FakeRetriever({"wiki": [wiki_doc], "raw": [raw_doc]}),
        answerer=FakeAnswerer([REFUSAL, REFUSAL]),
        refusal=REFUSAL,
    )

    response = await service.query("Who won the 1998 World Cup?", top_k=5)

    assert response.answer == REFUSAL
    assert response.sources == []
    assert service.retriever.calls == ["wiki", "raw"]


async def test_refusal_variants_are_recognised_and_uncited() -> None:
    """Cosmetic variants of the refusal still count as a refusal (#13 review).

    Local models drift on punctuation and quoting; an exact string match
    would let "I don’t have…" (curly apostrophe) or a quoted refusal slip
    through with citations attached.
    """
    from app.services.rag_service import REFUSAL, RagService

    variants = [
        REFUSAL.replace("'", "’"),  # curly apostrophe
        f'"{REFUSAL}"',  # model echoes the quoted sentence from the prompt
        REFUSAL.rstrip("."),  # missing final period
        REFUSAL.upper(),
    ]
    raw_doc = Document(
        page_content="Unrelated notes",
        metadata={"file_path": "notes/misc.md", "namespace": "raw"},
    )
    for variant in variants:
        service = RagService(
            retriever=FakeRetriever({"raw": [raw_doc]}),
            answerer=FakeAnswerer([variant]),
            refusal=REFUSAL,
        )

        response = await service.query("Who won the 1998 World Cup?", top_k=5)

        assert response.answer == REFUSAL, variant
        assert response.sources == [], variant


async def test_answer_mentioning_documents_is_not_a_refusal() -> None:
    """Normalisation must not swallow real answers that merely sound similar."""
    from app.services.rag_service import REFUSAL, RagService

    raw_doc = Document(
        page_content="Sat has the information in your documents folder.",
        metadata={"file_path": "notes/where.md", "namespace": "raw"},
    )
    answer = "Sat keeps that information in your documents folder."
    service = RagService(
        retriever=FakeRetriever({"raw": [raw_doc]}),
        answerer=FakeAnswerer([answer]),
        refusal=REFUSAL,
    )

    response = await service.query("Where does Sat keep notes?", top_k=5)

    assert response.answer == answer
    assert len(response.sources) == 1


async def test_response_cites_each_file_once_but_model_sees_every_chunk() -> None:
    """#157: deduplication is display-only; the answer context is unchanged."""
    from app.services.rag_service import REFUSAL, RagService

    raw_docs = [
        Document(
            page_content=f"Atlas chunk {i}",
            metadata={
                "file_path": "projects/atlas-migration.md",
                "namespace": "raw",
                "chunk_index": i,
                "score": score,
            },
        )
        for i, score in enumerate([0.64, 0.55, 0.54])
    ]
    answerer = FakeAnswerer(["The approved budget is AUD 48,500."])
    service = RagService(
        retriever=FakeRetriever({"raw": raw_docs}),
        answerer=answerer,
        refusal=REFUSAL,
    )

    response = await service.query("What is the approved budget?", top_k=5)

    assert answerer.calls[-1] == raw_docs
    assert [s.file_path for s in response.sources] == ["projects/atlas-migration.md"]
    assert response.sources[0].passages == 3


async def test_wiki_routed_answer_cites_original_path() -> None:
    from app.services.rag_service import REFUSAL, RagService

    wiki_doc = Document(
        page_content="Atlas budget AUD 48,500",
        metadata={
            "file_path": "wiki/projects/atlas-migration.md",
            "namespace": "wiki",
            "score": 0.7,
        },
    )
    service = RagService(
        retriever=FakeRetriever({"wiki": [wiki_doc]}),
        answerer=FakeAnswerer(["AUD 48,500."]),
        refusal=REFUSAL,
    )

    response = await service.query("Atlas budget?", top_k=5)

    assert [s.file_path for s in response.sources] == ["projects/atlas-migration.md"]
