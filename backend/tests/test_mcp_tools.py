"""Unit tests for the MCP tool handlers (#172), with fakes, no DB or Ollama.

``app.services.mcp_tools.KnowledgeTools`` is the thin adapter the MCP server
calls. These tests pin what it adds on top of the existing services and
nothing else: the size caps (top-k clamp, passage truncation), the untrusted
content notice, the refusal flag, and that ``ask`` really goes through
``RagService`` (so the refusal contract and the trace apply unchanged).
"""

from typing import Any

import pytest
from langchain_core.documents import Document

from app.core.config import settings
from app.models.schemas import SourceListResponse, SourceSummary
from app.services.mcp_tools import UNTRUSTED_NOTICE, KnowledgeTools
from app.services.rag_service import REFUSAL, RagService


def _doc(path: str, text: str, score: float = 0.8, page: int | None = 1) -> Document:
    """A retrieved chunk shaped like ``RetrievalService`` output."""
    return Document(
        page_content=text,
        metadata={
            "file_path": path,
            "page_number": page,
            "chunk_index": 0,
            "score": score,
            "namespace": "raw",
            "source_type": "local",
        },
    )


class FakeRetriever:
    """Records every call and returns canned chunks."""

    def __init__(self, docs: list[Document]) -> None:
        self.docs = docs
        self.calls: list[dict[str, Any]] = []

    async def retrieve(
        self,
        question: str,
        top_k: int = 5,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        self.calls.append({"question": question, "top_k": top_k, "ns": namespace})
        return self.docs[:top_k]


class FakeAnswerer:
    """Answers with a fixed string; records the docs it was given."""

    def __init__(self, answer: str) -> None:
        self.answer_text = answer
        self.seen: list[list[Document]] = []

    async def answer(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> str:
        self.seen.append(docs)
        return self.answer_text

    async def stream(self, *args: Any, **kwargs: Any):  # pragma: no cover
        yield self.answer_text


class RecordingSink:
    """A trace sink that keeps the traces it receives."""

    def __init__(self) -> None:
        self.traces: list[Any] = []

    def submit(self, trace: Any) -> None:
        self.traces.append(trace)


def _tools(
    docs: list[Document], answer: str = "The budget is 400.", sink: Any = None
) -> tuple[KnowledgeTools, FakeRetriever, FakeAnswerer]:
    retriever = FakeRetriever(docs)
    answerer = FakeAnswerer(answer)
    tools = KnowledgeTools(
        retriever=retriever,
        rag_factory=lambda: RagService(
            retriever=retriever, answerer=answerer, trace_sink=sink
        ),
        sources_reader=_fake_sources,
    )
    return tools, retriever, answerer


async def _fake_sources() -> SourceListResponse:
    return SourceListResponse(
        sources=[
            SourceSummary(
                id="1",
                type="local",
                label="Notes",
                detail="/home/me/notes",
                status="done",
                documents=3,
                chunks=12,
                created_at="2026-12-01T00:00:00+00:00",
            )
        ]
    )


async def test_search_returns_hits_with_citation_fields_and_notice() -> None:
    """Each hit carries path, page, chunk, score and the passage text."""
    tools, retriever, _ = _tools([_doc("notes/a.md", "Budget is 400.", 0.91)])

    result = await tools.search("budget?")

    assert result.notice == UNTRUSTED_NOTICE
    assert result.query == "budget?"
    hit = result.hits[0]
    assert hit.file_path == "notes/a.md"
    assert hit.page_number == 1
    assert hit.chunk_index == 0
    assert hit.score == pytest.approx(0.91)
    assert hit.text == "Budget is 400."
    assert hit.truncated is False
    # Search reads the user's own documents, not generated wiki pages.
    assert retriever.calls[0]["ns"] == "raw"


async def test_search_top_k_defaults_and_is_clamped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No top_k → the setting; a larger one → the cap; below 1 → 1."""
    monkeypatch.setattr(settings, "mcp_search_top_k", 3)
    monkeypatch.setattr(settings, "mcp_search_max_top_k", 4)
    docs = [_doc(f"f{i}.md", "x") for i in range(10)]
    tools, retriever, _ = _tools(docs)

    assert len((await tools.search("q")).hits) == 3
    assert len((await tools.search("q", top_k=50)).hits) == 4
    assert len((await tools.search("q", top_k=0)).hits) == 1
    assert [c["top_k"] for c in retriever.calls] == [3, 4, 1]


async def test_search_truncates_long_passages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Passage text is capped at MCP_PASSAGE_MAX_CHARS and marked truncated."""
    monkeypatch.setattr(settings, "mcp_passage_max_chars", 10)
    tools, _, _ = _tools([_doc("a.md", "0123456789ABCDEF")])

    hit = (await tools.search("q")).hits[0]

    assert hit.text == "0123456789"
    assert hit.truncated is True


async def test_ask_goes_through_rag_service_with_citations() -> None:
    """The answer and one source per file come from RagService unchanged."""
    sink = RecordingSink()
    tools, _, answerer = _tools(
        [_doc("notes/a.md", "Budget is 400."), _doc("notes/a.md", "More on 400.")],
        sink=sink,
    )

    result = await tools.ask("What is the budget?")

    assert result.answer == "The budget is 400."
    assert result.refused is False
    assert [s.file_path for s in result.sources] == ["notes/a.md"]
    assert result.notice == UNTRUSTED_NOTICE
    assert answerer.seen  # the real routing called the (fake) model
    # The trace applies unchanged: one trace per question, id returned.
    assert len(sink.traces) == 1
    assert result.trace_id == str(sink.traces[0].id)


async def test_ask_refusal_is_flagged_and_uncited() -> None:
    """The exact refusal sentence comes back with refused=True and no sources."""
    tools, _, _ = _tools([_doc("a.md", "Unrelated.")], answer=REFUSAL)

    result = await tools.ask("Who won the 1998 final?")

    assert result.answer == REFUSAL
    assert result.refused is True
    assert result.sources == []


async def test_ask_uses_the_mode_top_k() -> None:
    """``mode`` maps to the same per-mode top-k as POST /query."""
    from app.services.rag_service import MODE_CONFIGS

    tools, retriever, _ = _tools([_doc("a.md", "x")])

    await tools.ask("q", mode="fast")

    assert retriever.calls[0]["top_k"] == MODE_CONFIGS["fast"]["top_k"]


async def test_list_sources_returns_the_sources_rows() -> None:
    """list_sources passes the durable source summaries through."""
    tools, _, _ = _tools([])

    result = await tools.list_sources()

    assert [s.label for s in result.sources] == ["Notes"]
    assert result.sources[0].chunks == 12
