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
GREETING_RESPONSE = "Hi, how can I help you?"
GREETING_INPUTS = {
    "hi",
    "hi there",
    "hello",
    "hey",
    "hey there",
    "good morning",
    "good afternoon",
    "good evening",
}
CURRENT_ARTIFACT_PRIORITY_MARGIN = 0.05

MODE_CONFIGS: dict[str, dict] = {
    "fast": {
        "top_k": 5,
        "num_ctx": 4096,
        "style": "Be brief and direct. Answer in 1–3 sentences maximum.",
    },
    "medium": {
        "top_k": 10,
        "num_ctx": 8192,
        "style": "",
    },
    "high": {
        "top_k": 20,
        "num_ctx": 32768,
        "style": (
            "Be comprehensive and thorough. Use markdown headers and bullet points "
            "where appropriate. Cover every relevant aspect found in the context."
        ),
    },
}

SYSTEM_PROMPT = (
    "/no_think\n"
    "You are a personal knowledge assistant for the user.\n"
    "Answer using ONLY the provided context. Do not use outside knowledge.\n"
    "If the answer is not in the context, respond with EXACTLY this sentence "
    "and nothing else:\n"
    f'"{REFUSAL}"'
)


def _system_prompt_for_mode(mode: str) -> str:
    """Return the grounded system prompt with the mode style appended."""
    style = MODE_CONFIGS.get(mode, MODE_CONFIGS["medium"])["style"]
    if style:
        return f"{SYSTEM_PROMPT}\n{style}"
    return SYSTEM_PROMPT


def _is_small_talk(question: str) -> bool:
    """Return true for simple greetings that should not pay the RAG/LLM cost."""
    normalized = question.strip().lower().rstrip("!.?")
    return normalized in GREETING_INPUTS


def _build_retrieval_query(question: str) -> str:
    """Return the embedding query without metadata or chat-history dilution."""
    return question


def _normalize_file_path(file_path: str) -> str:
    """Normalize paths for current-artifact matching across OS separators."""
    return file_path.replace("\\", "/").strip().lower().strip("/")


def _clean_artifact_files(artifact_files: list[str]) -> list[str]:
    """Return non-empty artifact paths in original order without duplicates."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for file_path in artifact_files:
        stripped = file_path.strip()
        normalized = _normalize_file_path(stripped)
        if not stripped or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(stripped)
    return cleaned


def _candidate_top_k(effective_top_k: int, artifact_files: list[str]) -> int:
    """Fetch extra candidates when hints exist so artifact chunks can surface."""
    if not _clean_artifact_files(artifact_files):
        return effective_top_k
    return min(50, max(effective_top_k, effective_top_k * 3))


def _merge_current_artifact_results(
    current_results: list[Document],
    global_results: list[Document],
    limit: int,
) -> list[Document]:
    """Return strong current-chat artifact chunks first, then best fallback chunks."""
    candidates: list[tuple[Document, bool]] = []
    seen: set[tuple[str, int | None, int | None]] = set()
    for doc, is_current in [
        *((doc, True) for doc in current_results),
        *((doc, False) for doc in global_results),
    ]:
        key = (
            doc.metadata["file_path"],
            doc.metadata.get("page_number"),
            doc.metadata.get("chunk_index"),
        )
        if key in seen:
            continue
        seen.add(key)
        candidates.append((doc, is_current))

    best_score = max(
        (float(doc.metadata.get("score") or 0.0) for doc, _ in candidates),
        default=0.0,
    )
    candidates.sort(
        key=lambda item: (
            0
            if item[1]
            and float(item[0].metadata.get("score") or 0.0)
            >= best_score - CURRENT_ARTIFACT_PRIORITY_MARGIN
            else 1,
            -float(item[0].metadata.get("score") or 0.0),
        )
    )
    return [doc for doc, _ in candidates[:limit]]


def _conversation_context_prompt(conversation_context: str | None) -> str:
    """Return recent chat context for reference resolution, not grounding."""
    context = (conversation_context or "").strip()
    if not context:
        return ""
    return (
        "Conversation context (not authoritative; use only to resolve references):\n"
        f"{context}\n\n"
    )


class Retriever(Protocol):
    """Retriever protocol used by `RagService`."""

    async def retrieve(
        self,
        question: str,
        top_k: int = 5,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        """Return relevant context documents."""


class Answerer(Protocol):
    """Answer generator protocol used by `RagService`."""

    async def answer(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> str:
        """Generate a grounded answer from provided context docs."""


class OllamaAnswerer:
    """Grounded answer generator backed by local Ollama."""

    def __init__(self, chat_model=ChatOllama) -> None:
        self.chat_model = chat_model

    async def answer(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> str:
        """Format context blocks and ask the local LLM for an answer."""
        context_blocks = [
            f"[{i}] (source: {doc.metadata.get('file_path', 'unknown')})\n"
            f"{doc.page_content}"
            for i, doc in enumerate(docs, 1)
        ]
        context = "\n\n".join(context_blocks)
        prompt_context = _conversation_context_prompt(conversation_context)
        user_prompt = f"Context:\n{context}\n\n{prompt_context}Question: {question}"
        mode_cfg = MODE_CONFIGS.get(mode, MODE_CONFIGS["medium"])
        llm = self.chat_model(
            model=settings.llm_model,
            base_url=settings.ollama_base_url,
            temperature=0,
            num_ctx=mode_cfg["num_ctx"],
        )
        response = await llm.ainvoke(
            [
                SystemMessage(content=_system_prompt_for_mode(mode)),
                HumanMessage(content=user_prompt),
            ]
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

    async def _answer(
        self,
        question: str,
        docs: list[Document],
        mode: str,
        conversation_context: str | None,
    ) -> str:
        """Call the answerer while preserving older test fakes."""
        try:
            return await self.answerer.answer(
                question,
                docs,
                mode=mode,
                conversation_context=conversation_context,
            )
        except TypeError:
            return await self.answerer.answer(question, docs)

    async def _retrieve(
        self,
        question: str,
        top_k: int,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        """Call retrievers with the richest supported signature.

        The production retriever accepts both ``namespace`` and ``file_paths``.
        Older unit-test fakes from Phase 1 accepted smaller signatures, so this
        adapter keeps those tests focused on routing behavior instead of fake
        method parameters.
        """
        try:
            return await self.retriever.retrieve(
                question,
                top_k=top_k,
                namespace=namespace,
                file_paths=file_paths,
            )
        except TypeError:
            if file_paths is not None:
                try:
                    return await self.retriever.retrieve(
                        question,
                        top_k=top_k,
                        file_paths=file_paths,
                    )
                except TypeError:
                    pass
            if namespace is not None:
                try:
                    return await self.retriever.retrieve(
                        question,
                        top_k=top_k,
                        namespace=namespace,
                    )
                except TypeError:
                    pass
            return await self.retriever.retrieve(question, top_k=top_k)

    async def query(
        self,
        question: str,
        top_k: int = 10,
        mode: str = "medium",
        conversation_context: str | None = None,
        artifact_files: list[str] | None = None,
    ) -> QueryResponse:
        """Answer a question with current-artifact, wiki, then raw routing."""
        if _is_small_talk(question):
            return QueryResponse(answer=GREETING_RESPONSE, sources=[])

        retrieval_query = _build_retrieval_query(question)
        cleaned_artifacts = _clean_artifact_files(artifact_files or [])
        candidate_top_k = _candidate_top_k(top_k, cleaned_artifacts)

        if cleaned_artifacts:
            current_docs = await self._retrieve(
                retrieval_query,
                top_k=top_k,
                namespace="raw",
                file_paths=cleaned_artifacts,
            )
            global_docs = await self._retrieve(
                retrieval_query,
                top_k=candidate_top_k,
                namespace="raw",
            )
            raw_docs = _merge_current_artifact_results(
                current_docs, global_docs, limit=top_k
            )
            if raw_docs:
                raw_answer = await self._answer(
                    question, raw_docs, mode, conversation_context
                )
                if raw_answer.strip() != self.refusal:
                    return QueryResponse(
                        answer=raw_answer,
                        sources=_sources_from_documents(raw_docs),
                    )

        wiki_docs = await self._retrieve(
            retrieval_query, top_k=top_k, namespace="wiki"
        )
        if wiki_docs:
            wiki_answer = await self._answer(
                question, wiki_docs, mode, conversation_context
            )
            if wiki_answer.strip() != self.refusal:
                return QueryResponse(
                    answer=wiki_answer,
                    sources=_sources_from_documents(wiki_docs),
                )

        raw_docs = await self._retrieve(
            retrieval_query, top_k=top_k, namespace="raw"
        )
        if not raw_docs:
            return QueryResponse(answer=self.refusal, sources=[])

        raw_answer = await self._answer(question, raw_docs, mode, conversation_context)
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
