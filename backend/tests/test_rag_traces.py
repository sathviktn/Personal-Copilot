"""``RagService`` records one answer trace per question (#184).

``query`` (``POST /query``) and ``stream`` (``POST /query/stream``) walk the
same tiers, so they must produce the same trace for the same question; the
only differences allowed are ``streamed`` and the stream's first-token time.
Retrieval, the model and the sink are fakes and the clock is injected, so
these tests need neither Ollama nor Postgres and never sleep.
"""

from collections.abc import AsyncIterator

import pytest
from langchain_core.documents import Document

from app.core.config import settings
from app.models.schemas import AnswerTrace
from app.services.answer_trace import trace_stage
from app.services.rag_service import GREETING_RESPONSE, REFUSAL, RagService


class FakeClock:
    """Shared fake ``perf_counter``; fakes advance it to simulate work."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000


def _doc(path: str, namespace: str = "raw", score: float = 0.9) -> Document:
    return Document(
        page_content=f"Text of {path}.",
        metadata={
            "file_path": path,
            "namespace": namespace,
            "score": score,
            "page_number": None,
            "chunk_index": 0,
        },
    )


class FakeRetriever:
    """Fixed chunks per namespace; 10 ms embedding + 5 ms search each call."""

    def __init__(self, clock: FakeClock, docs: dict[str, list[Document]]) -> None:
        self.clock = clock
        self.docs = docs

    async def retrieve(
        self,
        question: str,
        top_k: int = 5,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        del question, top_k, file_paths
        with trace_stage("embed"):
            self.clock.advance(10)
        self.clock.advance(5)
        return self.docs.get(namespace or "raw", [])


class FakeAnswerer:
    """Answers per tier from a script; each call costs 100 ms."""

    def __init__(self, clock: FakeClock, answers: dict[str, str]) -> None:
        self.clock = clock
        self.answers = answers

    def _pick(self, docs: list[Document]) -> str:
        return self.answers[docs[0].metadata["namespace"]]

    async def answer(self, question, docs, mode="medium", conversation_context=None):
        del question, mode, conversation_context
        self.clock.advance(100)
        return self._pick(docs)

    async def stream(
        self, question, docs, mode="medium", conversation_context=None
    ) -> AsyncIterator[str]:
        del question, mode, conversation_context
        text = self._pick(docs)
        self.clock.advance(30)
        yield text[: len(text) // 2]
        self.clock.advance(70)
        yield text[len(text) // 2 :]


class ListSink:
    """Collects submitted traces."""

    def __init__(self) -> None:
        self.traces: list[AnswerTrace] = []

    def submit(self, trace: AnswerTrace) -> None:
        self.traces.append(trace)


class BrokenSink:
    """A sink whose every write fails."""

    def submit(self, trace: AnswerTrace) -> None:
        raise RuntimeError("database is gone")


def _service(clock, docs, answers, sink=None, hyde=None) -> RagService:
    return RagService(
        retriever=FakeRetriever(clock, docs),
        answerer=FakeAnswerer(clock, answers),
        refusal=REFUSAL,
        hyde=hyde,
        trace_sink=sink if sink is not None else ListSink(),
        trace_clock=clock,
    )


WIKI_AND_RAW = {
    "wiki": [_doc("wiki/notes/home.md", "wiki")],
    "raw": [_doc("notes/home.md"), _doc("notes/other.md", score=0.3)],
}


async def _ask(service: RagService, streamed: bool, question: str = "Where?"):
    """Run one question through either path; return the final payload."""
    if not streamed:
        return (await service.query(question, top_k=5, mode="fast")).model_dump()
    events = [e async for e in service.stream(question, top_k=5, mode="fast")]
    return events[-1].data


@pytest.mark.parametrize("streamed", [False, True])
async def test_wiki_answer_is_traced(streamed: bool) -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {"wiki": "You live in Melbourne."}, sink)

    payload = await _ask(service, streamed)

    (trace,) = sink.traces
    assert payload["trace_id"] == str(trace.id)
    assert (trace.outcome, trace.answer_tier, trace.wiki_refused) == (
        "answered",
        "wiki",
        False,
    )
    assert trace.streamed is streamed
    assert [p.cited for p in trace.passages] == [True]


@pytest.mark.parametrize("streamed", [False, True])
async def test_raw_fallback_is_traced(streamed: bool) -> None:
    clock, sink = FakeClock(), ListSink()
    answers = {"wiki": REFUSAL, "raw": "Melbourne, per your notes."}
    service = _service(clock, WIKI_AND_RAW, answers, sink)

    await _ask(service, streamed)

    (trace,) = sink.traces
    assert (trace.outcome, trace.answer_tier, trace.wiki_refused) == (
        "answered",
        "raw",
        True,
    )
    assert [(p.tier, p.file_path, p.cited) for p in trace.passages] == [
        ("wiki", "wiki/notes/home.md", False),
        ("raw", "notes/home.md", True),
        ("raw", "notes/other.md", False),
    ]


@pytest.mark.parametrize("streamed", [False, True])
async def test_refusal_is_traced(streamed: bool) -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {"wiki": REFUSAL, "raw": REFUSAL}, sink)

    payload = await _ask(service, streamed)

    (trace,) = sink.traces
    assert payload["answer"] == REFUSAL
    assert (trace.outcome, trace.refused, trace.answer_tier) == (
        "refused",
        True,
        None,
    )
    assert [t.result for t in trace.tiers] == ["refused", "refused"]


@pytest.mark.parametrize("streamed", [False, True])
async def test_nothing_retrieved_is_a_refusal_without_a_model_call(
    streamed: bool,
) -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, {}, {}, sink)

    await _ask(service, streamed)

    (trace,) = sink.traces
    assert trace.outcome == "refused"
    assert [(t.tier, t.result) for t in trace.tiers] == [
        ("wiki", "empty"),
        ("raw", "empty"),
    ]
    assert trace.timings.generate_ms == 0


@pytest.mark.parametrize("streamed", [False, True])
async def test_greeting_is_traced_without_retrieval(streamed: bool) -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {}, sink)

    payload = await _ask(service, streamed, question="hi")

    (trace,) = sink.traces
    assert payload["answer"] == GREETING_RESPONSE
    assert (trace.outcome, trace.tiers, trace.passages) == ("greeting", [], [])


@pytest.mark.parametrize("streamed", [False, True])
async def test_stage_timings_add_up_to_the_total(streamed: bool) -> None:
    """Raw fallback: two retrievals (10 embed + 5 search) and two answers."""
    clock, sink = FakeClock(), ListSink()
    answers = {"wiki": REFUSAL, "raw": "Melbourne."}
    service = _service(clock, WIKI_AND_RAW, answers, sink)

    await _ask(service, streamed)

    timings = sink.traces[0].timings
    assert (timings.embed_ms, timings.retrieve_ms, timings.generate_ms) == (
        20,
        10,
        200,
    )
    assert timings.hyde_ms is None
    assert timings.total_ms == 230
    stages = timings.embed_ms + timings.retrieve_ms + timings.generate_ms
    assert stages == pytest.approx(timings.total_ms, abs=1)


async def test_stream_records_time_to_first_visible_token() -> None:
    """The wiki refusal shows nothing; the first raw token is at 160 ms."""
    clock, sink = FakeClock(), ListSink()
    answers = {"wiki": REFUSAL, "raw": "Melbourne, per your notes."}
    service = _service(clock, WIKI_AND_RAW, answers, sink)

    await _ask(service, streamed=True)

    # wiki: 15 retrieve + 100 refused generate; raw: 15 retrieve + 30 to token.
    assert sink.traces[0].timings.first_token_ms == 160


async def test_json_path_has_no_first_token_time() -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {"wiki": "Home."}, sink)

    await _ask(service, streamed=False)

    assert sink.traces[0].timings.first_token_ms is None


async def test_query_and_stream_record_the_same_trace() -> None:
    """One shared path: only ``streamed``, ids, times and first token differ."""
    answers = {"wiki": REFUSAL, "raw": "Melbourne, per your notes."}
    traces = []
    for streamed in (False, True):
        clock, sink = FakeClock(), ListSink()
        await _ask(_service(clock, WIKI_AND_RAW, answers, sink), streamed)
        traces.append(sink.traces[0])

    def comparable(trace: AnswerTrace) -> dict:
        data = trace.model_dump(exclude={"id", "created_at", "streamed"})
        data["timings"].pop("first_token_ms")
        return data

    assert comparable(traces[0]) == comparable(traces[1])


async def test_hyde_stage_is_timed_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, sink = FakeClock(), ListSink()

    class SlowHyde:
        async def generate(self, question: str) -> str:
            clock.advance(50)
            return "A hypothetical passage."

    monkeypatch.setattr(settings, "hyde_enabled", True)
    service = _service(clock, WIKI_AND_RAW, {"wiki": "Home."}, sink, SlowHyde())

    await _ask(service, streamed=False)

    timings = sink.traces[0].timings
    assert timings.hyde_ms == 50
    assert timings.total_ms == 50 + 15 + 100
    assert sink.traces[0].config["hyde"] is True


@pytest.mark.parametrize("streamed", [False, True])
async def test_a_failing_sink_never_breaks_the_answer(
    streamed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FakeClock()
    service = _service(clock, WIKI_AND_RAW, {"wiki": "Home."}, BrokenSink())

    payload = await _ask(service, streamed)

    assert payload["answer"] == "Home."
    assert "Answer trace not recorded" in caplog.text


@pytest.mark.parametrize("streamed", [False, True])
async def test_a_model_failure_is_traced_and_still_raised(streamed: bool) -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {}, sink)  # KeyError on answer

    with pytest.raises(KeyError):
        await _ask(service, streamed)

    (trace,) = sink.traces
    assert (trace.outcome, trace.error) == ("error", "KeyError")


async def test_closing_a_stream_early_is_traced_as_stopped() -> None:
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {"wiki": "You live in Melbourne."}, sink)

    events = service.stream("Where?", top_k=5, mode="fast")
    async for event in events:
        if event.event == "token":
            break
    await events.aclose()

    (trace,) = sink.traces
    assert trace.outcome == "stopped"


async def test_without_a_sink_nothing_is_traced() -> None:
    """Tracing off (``TRACE_RETENTION_DAYS=0``): ``trace_id`` is null."""
    clock = FakeClock()
    service = RagService(
        retriever=FakeRetriever(clock, WIKI_AND_RAW),
        answerer=FakeAnswerer(clock, {"wiki": "Home."}),
        trace_clock=clock,
    )

    assert (await service.query("Where?")).trace_id is None
    events = [e async for e in service.stream("Where?")]
    assert events[-1].data["trace_id"] is None


async def test_chat_upload_tier_is_traced_as_artifact() -> None:
    """Current-chat uploads are tried first and named ``artifact``."""
    clock, sink = FakeClock(), ListSink()
    service = _service(clock, WIKI_AND_RAW, {"raw": "From your upload."}, sink)

    await service.query("Where?", top_k=5, artifact_files=["notes/home.md"])

    (trace,) = sink.traces
    assert (trace.answer_tier, trace.tiers[0].tier) == ("artifact", "artifact")
    # Two searches (this chat's files, then global top-up), each embedded.
    assert (trace.timings.embed_ms, trace.timings.retrieve_ms) == (20, 10)


@pytest.mark.parametrize("streamed", [False, True])
async def test_answer_bearing_file_is_cited_and_traced_as_cited(
    streamed: bool,
) -> None:
    """#234: a file the answer quotes is cited on both paths, and so traced.

    ``notes/budget.md`` scores 0.30 under the best file, past the 0.15
    margin, but holds the "400" the answer states; ``notes/gym.md`` does
    not, and stays uncited.
    """
    budget = _doc("notes/budget.md", score=0.6)
    budget.page_content = "| Trip fund | $400/month |"
    docs = {"raw": [_doc("notes/trip.md"), budget, _doc("notes/gym.md", score=0.6)]}
    answers = {"raw": "You save 400 a month, per your notes."}
    sink = ListSink()

    payload = await _ask(_service(FakeClock(), docs, answers, sink), streamed)

    cited = [source["file_path"] for source in payload["sources"]]
    assert cited == ["notes/trip.md", "notes/budget.md"]
    marks = {p.file_path: p.cited for p in sink.traces[0].passages}
    assert marks == {
        "notes/trip.md": True,
        "notes/budget.md": True,
        "notes/gym.md": False,
    }
