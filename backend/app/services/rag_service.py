"""Wiki-first RAG orchestration for Phase 2 queries.

The service owns routing policy: try wiki chunks first, then fall back
to raw chunks when the wiki layer is empty or explicitly refuses. The
retriever and answerer are injectable so tests can pin control flow
without needing Ollama or Postgres.
"""

from typing import Protocol

from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama

from app.core.config import settings
from app.models.schemas import QueryResponse, QuerySource
from app.services.retrieval import RetrievalService

REFUSAL = "I don't have that information in your documents."

SYSTEM_PROMPT = (
    "/no_think\n"
    "You are a personal knowledge assistant for the user.\n"
    "Answer using ONLY the provided context. Do not use outside knowledge.\n"
    "If the answer is not in the context, respond with EXACTLY this sentence "
    "and nothing else:\n"
    f'"{REFUSAL}"'
)


class Retriever(Protocol):
    """Retriever protocol used by `RagService`."""

    async def retrieve(
        self,
        question: str,
        top_k: int = 5,
        namespace: str | None = None,
    ) -> list[Document]:
        """Return relevant context documents."""


class Answerer(Protocol):
    """Answer generator protocol used by `RagService`."""

    async def answer(self, question: str, docs: list[Document]) -> str:
        """Generate a grounded answer from provided context docs."""


class OllamaAnswerer:
    """Grounded answer generator backed by local Ollama."""

    async def answer(self, question: str, docs: list[Document]) -> str:
        """Format context blocks and ask the local LLM for an answer."""
        context_blocks = [
            f"[{i}] (source: {doc.metadata.get('file_path', 'unknown')})\n"
            f"{doc.page_content}"
            for i, doc in enumerate(docs, 1)
        ]
        context = "\n\n".join(context_blocks)
        user_prompt = f"Context:\n{context}\n\nQuestion: {question}"
        llm = ChatOllama(
            model=settings.llm_model,
            base_url=settings.ollama_base_url,
            temperature=0,
        )
        response = await llm.ainvoke(
            [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_prompt)]
        )
        return str(response.content).strip()


class RagService:
    """Query service that prefers wiki context and falls back to raw RAG."""

    def __init__(
        self,
        retriever: Retriever | None = None,
        answerer: Answerer | None = None,
        refusal: str = REFUSAL,
    ) -> None:
        self.retriever = retriever or RetrievalService()
        self.answerer = answerer or OllamaAnswerer()
        self.refusal = refusal

    async def query(self, question: str, top_k: int = 5) -> QueryResponse:
        """Answer a question with wiki-first, raw-fallback routing."""
        wiki_docs = await self.retriever.retrieve(
            question, top_k=top_k, namespace="wiki"
        )
        if wiki_docs:
            wiki_answer = await self.answerer.answer(question, wiki_docs)
            if wiki_answer.strip() != self.refusal:
                return QueryResponse(
                    answer=wiki_answer,
                    sources=_sources_from_documents(wiki_docs),
                )

        raw_docs = await self.retriever.retrieve(question, top_k=top_k, namespace="raw")
        if not raw_docs:
            return QueryResponse(answer=self.refusal, sources=[])

        raw_answer = await self.answerer.answer(question, raw_docs)
        return QueryResponse(
            answer=raw_answer,
            sources=_sources_from_documents(raw_docs),
        )


def _sources_from_documents(docs: list[Document]) -> list[QuerySource]:
    """Map retrieved documents into API citation objects."""
    return [
        QuerySource(
            file_path=doc.metadata.get("file_path", "unknown"),
            namespace=doc.metadata.get("namespace", "raw"),
            page_number=doc.metadata.get("page_number"),
            chunk_index=doc.metadata.get("chunk_index"),
            score=doc.metadata.get("score"),
        )
        for doc in docs
    ]
