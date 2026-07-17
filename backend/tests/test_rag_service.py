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
