"""Streamed answers: event order and the refusal contract (#167).

``RagService.stream`` yields the same answer ``RagService.query`` returns,
but as events: ``status`` while it works, ``token`` deltas as the model
writes, then one ``done`` carrying the authoritative answer and citations.
The hard part is the refusal contract (CLAUDE.md rule 1, #13): the user
must never see text that is later replaced by "I don't have that
information in your documents.", and a wiki-tier refusal must never flash
before the raw-tier answer. These tests pin that with a fake answerer that
yields scripted chunks, so they need neither Ollama nor Postgres.
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import BaseMessage

from app.core.config import settings
from app.services.answer_stream import RefusalGate, StreamEvent, is_refusal
from app.services.rag_service import (
    GREETING_RESPONSE,
    REFUSAL,
    OllamaAnswerer,
    RagService,
)


def _doc(path: str, namespace: str = "raw", score: float = 0.9) -> Document:
    """One retrieved chunk with the metadata the citation builder reads."""
    return Document(
        page_content=f"Content of {path}.",
        metadata={
            "file_path": path,
            "namespace": namespace,
            "score": score,
            "page_number": None,
            "chunk_index": 0,
        },
    )


class FakeRetriever:
    """Returns fixed chunks per namespace and records which were asked for."""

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


class ScriptedStreamAnswerer:
    """Answerer fake: each call streams the next scripted list of chunks.

    An ``Exception`` inside a script is raised at that point in the stream,
    which is how a model dying mid-answer is simulated. ``answer`` joins the
    same script, so the non-streaming path can be compared like for like.
    """

    def __init__(self, scripts: list[list[str | Exception]]) -> None:
        self.scripts = scripts
        self.calls: list[list[Document]] = []

    async def stream(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> AsyncIterator[str]:
        del question, mode, conversation_context
        self.calls.append(docs)
        for chunk in self.scripts.pop(0):
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    async def answer(
        self,
        question: str,
        docs: list[Document],
        mode: str = "medium",
        conversation_context: str | None = None,
    ) -> str:
        del question, mode, conversation_context
        self.calls.append(docs)
        return "".join(str(chunk) for chunk in self.scripts.pop(0)).strip()


def _service(
    docs_by_namespace: dict[str, list[Document]],
    scripts: list[list[str | Exception]],
) -> RagService:
    return RagService(
        retriever=FakeRetriever(docs_by_namespace),
        answerer=ScriptedStreamAnswerer(scripts),
        refusal=REFUSAL,
    )


async def _collect(service: RagService, question: str = "What?") -> list[StreamEvent]:
    return [event async for event in service.stream(question, top_k=5)]


def _tokens(events: list[StreamEvent]) -> list[str]:
    return [event.data["text"] for event in events if event.event == "token"]


def _done(events: list[StreamEvent]) -> dict[str, Any]:
    assert events[-1].event == "done", [e.event for e in events]
    return events[-1].data


# --------------------------------------------------------------------------
# Event order and the plain streamed answer
# --------------------------------------------------------------------------


async def test_answer_streams_tokens_then_one_done_with_sources() -> None:
    """Status first, tokens as they come, then done with the citations."""
    service = _service(
        {"raw": [_doc("notes/sat.md")]},
        [["Sat ", "builds ", "Personal Copilot."]],
    )

    events = await _collect(service)

    kinds = [event.event for event in events]
    assert kinds[:2] == ["status", "status"]
    assert [e.data["stage"] for e in events[:2]] == ["searching", "answering"]
    assert kinds[-1] == "done"
    assert kinds.count("done") == 1
    assert "".join(_tokens(events)) == "Sat builds Personal Copilot."
    done = _done(events)
    assert done["answer"] == "Sat builds Personal Copilot."
    assert [s["file_path"] for s in done["sources"]] == ["notes/sat.md"]


async def test_tokens_join_to_the_done_answer_even_with_leading_whitespace() -> None:
    """The streamed text and the authoritative answer never disagree."""
    service = _service(
        {"raw": [_doc("a.md")]},
        [["\n", "  Alpha", " is the first letter.", "\n"]],
    )

    events = await _collect(service)

    assert "".join(_tokens(events)).strip() == _done(events)["answer"]
    assert _tokens(events)[0].startswith("Alpha")


async def test_greeting_is_a_single_done_without_a_model_call() -> None:
    """Small talk costs nothing: no status, no retrieval, no model."""
    service = _service({"raw": [_doc("a.md")]}, [])

    events = await _collect(service, "Hello!")

    assert [event.event for event in events] == ["done"]
    assert events[0].data == {
        "answer": GREETING_RESPONSE,
        "sources": [],
        "trace_id": None,
    }
    assert service.retriever.calls == []


async def test_nothing_retrieved_is_the_refusal_without_a_model_call() -> None:
    """Empty retrieval short-circuits: one done, the refusal, zero sources."""
    service = _service({}, [])

    events = await _collect(service)

    assert _tokens(events) == []
    assert [e.event for e in events if e.event != "status"] == ["done"]
    assert _done(events) == {"answer": REFUSAL, "sources": [], "trace_id": None}
    assert service.answerer.calls == []


# --------------------------------------------------------------------------
# The refusal contract
# --------------------------------------------------------------------------


async def test_refusal_split_across_chunks_is_never_streamed() -> None:
    """A refusal arriving in pieces is held back, then sent once in done."""
    service = _service(
        {"raw": [_doc("a.md")]},
        [["I don", "'t have that info", "rmation in your documents."]],
    )

    events = await _collect(service)

    assert _tokens(events) == []
    assert _done(events) == {"answer": REFUSAL, "sources": [], "trace_id": None}


async def test_answer_that_starts_like_the_refusal_is_released_whole() -> None:
    """Held text flushes in one piece the moment it stops matching."""
    service = _service(
        {"raw": [_doc("a.md")]},
        [["I don", "'t ", "know his age", ", but Sat lives in Melbourne."]],
    )

    events = await _collect(service)

    tokens = _tokens(events)
    assert tokens[0] == "I don't know his age"
    assert "".join(tokens) == "I don't know his age, but Sat lives in Melbourne."
    assert _done(events)["answer"] == "".join(tokens)
    assert _done(events)["sources"]


async def test_wiki_refusal_is_silent_and_raw_answer_streams() -> None:
    """The wiki tier's refusal never reaches the user; raw answers instead."""
    service = _service(
        {"wiki": [_doc("wiki/a.md", "wiki")], "raw": [_doc("a.md")]},
        [
            ["I don't have that ", "information in your documents."],
            ["Raw ", "answer."],
        ],
    )

    events = await _collect(service)

    assert "".join(_tokens(events)) == "Raw answer."
    assert _done(events)["answer"] == "Raw answer."
    assert [s["namespace"] for s in _done(events)["sources"]] == ["raw"]
    assert service.retriever.calls == ["wiki", "raw"]


async def test_refusal_from_every_tier_is_emitted_once_without_sources() -> None:
    """Wiki and raw both refuse: one done, the exact refusal, no citations."""
    service = _service(
        {"wiki": [_doc("wiki/a.md", "wiki")], "raw": [_doc("a.md")]},
        [['"I don’t have that information in your documents."'], [REFUSAL]],
    )

    events = await _collect(service)

    assert _tokens(events) == []
    assert _done(events) == {"answer": REFUSAL, "sources": [], "trace_id": None}


async def test_model_error_mid_stream_propagates_after_partial_tokens() -> None:
    """A dying model raises out of the stream; the API turns it into ``error``."""
    service = _service(
        {"raw": [_doc("a.md")]},
        [["Partial ", "answer", RuntimeError("ollama went away")]],
    )
    events: list[StreamEvent] = []

    with pytest.raises(RuntimeError, match="ollama went away"):
        async for event in service.stream("What?", top_k=5):
            events.append(event)

    assert "".join(_tokens(events)) == "Partial answer"
    assert all(event.event != "done" for event in events)


@pytest.mark.parametrize(
    ("docs", "scripts"),
    [
        ({"raw": [_doc("a.md")]}, [["Alpha ", "beta."]]),
        (
            {"raw": [_doc("a.md")]},
            [["I don", "'t have that information in your documents."]],
        ),
        (
            {"wiki": [_doc("wiki/a.md", "wiki")], "raw": [_doc("a.md"), _doc("b.md")]},
            [[REFUSAL], ["From raw."]],
        ),
        ({}, []),
    ],
)
async def test_stream_and_query_give_the_same_final_answer(
    docs: dict[str, list[Document]], scripts: list[list[str | Exception]]
) -> None:
    """One routing path: the streamed done equals the JSON response."""
    streamed = _done(await _collect(_service(docs, [list(s) for s in scripts])))

    response = await _service(docs, [list(s) for s in scripts]).query("What?", top_k=5)

    assert streamed == response.model_dump()


# --------------------------------------------------------------------------
# RefusalGate unit behaviour
# --------------------------------------------------------------------------


def test_gate_holds_every_prefix_of_the_refusal() -> None:
    """Character by character, nothing is released while it could refuse."""
    gate = RefusalGate(REFUSAL)

    released = "".join(gate.feed(char) for char in REFUSAL)

    assert released == ""
    assert gate.is_refusal
    assert gate.finish() == ""


def test_gate_holds_cosmetic_variants_of_the_refusal() -> None:
    """Quotes, curly apostrophes and case drift are still the refusal (#13)."""
    gate = RefusalGate(REFUSAL)

    released = gate.feed('"i don’t HAVE that information in your documents."')

    assert released == ""
    assert gate.is_refusal


def test_gate_releases_held_text_when_the_answer_continues_past_it() -> None:
    """The refusal followed by more text is an answer, released whole."""
    gate = RefusalGate(REFUSAL)

    first = gate.feed(REFUSAL)
    second = gate.feed(" But the notes mention Alpha.")

    assert first == ""
    assert second == f"{REFUSAL} But the notes mention Alpha."
    assert not gate.is_refusal


def test_gate_releases_a_short_answer_that_ends_inside_the_prefix() -> None:
    """Text that stopped while still looking like the refusal is flushed."""
    gate = RefusalGate(REFUSAL)

    assert gate.feed("I") == ""
    assert gate.finish() == "I"


def test_gate_passes_ordinary_text_straight_through() -> None:
    gate = RefusalGate(REFUSAL)

    assert gate.feed("Alpha") == "Alpha"
    assert gate.feed(" beta") == " beta"
    assert gate.finish() == ""


def test_is_refusal_matches_whole_sentence_only() -> None:
    assert is_refusal(REFUSAL, REFUSAL)
    assert not is_refusal(f"{REFUSAL} Except Alpha.", REFUSAL)


def test_stream_event_encodes_as_server_sent_event() -> None:
    """One ``event:`` line, one JSON ``data:`` line, blank-line terminated."""
    encoded = StreamEvent(event="token", data={"text": "a\nb"}).to_sse()

    assert encoded == 'event: token\ndata: {"text": "a\\nb"}\n\n'


# --------------------------------------------------------------------------
# OllamaAnswerer.stream shares the non-streaming prompt and model settings
# --------------------------------------------------------------------------


class _Chunk:
    def __init__(self, content: Any) -> None:
        self.content = content


def _recording_streaming_model() -> tuple[type, list[dict[str, Any]], list[Any]]:
    """``ChatOllama`` stand-in that records kwargs and messages for both calls."""
    constructed: list[dict[str, Any]] = []
    sent: list[Any] = []

    class _Model:
        def __init__(self, **kwargs: Any) -> None:
            constructed.append(kwargs)

        async def ainvoke(self, messages: list[BaseMessage]) -> _Chunk:
            sent.append(messages)
            return _Chunk("Alpha beta.")

        async def astream(self, messages: list[BaseMessage]) -> AsyncIterator[_Chunk]:
            sent.append(messages)
            for piece in ["Alpha", "", [], " beta."]:
                yield _Chunk(piece)

    return _Model, constructed, sent


@pytest.mark.parametrize("mode", ["fast", "medium", "high"])
async def test_streaming_answerer_uses_the_same_prompt_and_settings(
    mode: str,
) -> None:
    """Same messages, ``reasoning=False`` and shared ``num_ctx`` (#155, #158)."""
    model, constructed, sent = _recording_streaming_model()
    answerer = OllamaAnswerer(chat_model=model)
    docs = [_doc("a.md")]

    await answerer.answer("What is alpha?", docs, mode, "user: hi")
    streamed = [
        piece
        async for piece in answerer.stream("What is alpha?", docs, mode, "user: hi")
    ]

    assert streamed == ["Alpha", " beta."]
    assert sent[0] == sent[1]
    assert constructed[0] == constructed[1]
    assert constructed[1]["reasoning"] is False
    assert constructed[1]["num_ctx"] == settings.llm_num_ctx
    assert constructed[1]["temperature"] == 0
