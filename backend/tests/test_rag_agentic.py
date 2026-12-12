"""``RagService`` with the agentic retrieval loop switched on (#171).

The loop sits inside the shared tier walk, so ``query`` and ``stream`` must
behave the same: same searches, same context for the answer, same trace.
These tests pin the contract the issue sets:

* off by default, off in Fast mode, and off when only one round is allowed;
* hard caps on rounds and on time; a check that fails or runs out of time
  ends the loop and the answer is written from what was found;
* the refusal contract is unchanged, and the stream never shows a refusal
  in part;
* the stream says "searching again" before a second search;
* every check is traced on its tier, with the passages it added.

Retrieval, the check and the answer are fakes driven by a fake clock, so
nothing here needs Ollama or Postgres.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator

import pytest
from langchain_core.documents import Document

from app.core.config import settings
from app.models.schemas import AnswerTrace
from app.services.agentic_retrieval import Verdict
from app.services.rag_service import REFUSAL, RagService

QUESTION = "How much did I save and when do I leave?"


class FakeClock:
    """Shared fake ``perf_counter``; fakes advance it to simulate work."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000


def _doc(
    path: str, chunk: int = 0, namespace: str = "raw", text: str | None = None
) -> Document:
    return Document(
        page_content=text or f"Facts from {path} chunk {chunk}.",
        metadata={
            "file_path": path,
            "namespace": namespace,
            "score": 0.8,
            "page_number": None,
            "chunk_index": chunk,
        },
    )


class FakeRetriever:
    """Returns ``by_query[(namespace, query)]`` or the namespace default."""

    def __init__(self, clock, defaults, by_query=None) -> None:
        self.clock = clock
        self.defaults: dict[str, list[Document]] = defaults
        self.by_query: dict[tuple[str, str], list[Document]] = by_query or {}
        self.calls: list[tuple[str | None, str]] = []

    async def retrieve(self, question, top_k=5, namespace=None, file_paths=None):
        del top_k, file_paths
        self.clock.advance(10)
        self.calls.append((namespace, question))
        key = (namespace or "raw", question)
        return list(self.by_query.get(key, self.defaults.get(namespace or "raw", [])))


class ScriptedJudge:
    """Replies with the next scripted verdict (or raises it); 200 ms a call."""

    def __init__(self, clock, verdicts) -> None:
        self.clock = clock
        self.verdicts = list(verdicts)
        self.seen: list[list[str]] = []

    async def judge(self, question, docs, conversation_context=None) -> Verdict:
        del question, conversation_context
        self.clock.advance(200)
        self.seen.append([d.metadata["file_path"] for d in docs])
        reply = self.verdicts.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class RecordingAnswerer:
    """Answers with ``answer`` (or the refusal) and keeps each context."""

    def __init__(self, clock, answer="You saved $400 and leave on 3 April.") -> None:
        self.clock = clock
        self.answer_text = answer
        self.contexts: list[list[str]] = []

    def _reply(self, docs) -> str:
        self.contexts.append([d.metadata["file_path"] for d in docs])
        self.clock.advance(100)
        return self.answer_text

    async def answer(self, question, docs, mode="medium", conversation_context=None):
        del question, mode, conversation_context
        return self._reply(docs)

    async def stream(
        self, question, docs, mode="medium", conversation_context=None
    ) -> AsyncIterator[str]:
        del question, mode, conversation_context
        text = self._reply(docs)
        for word in text.split(" "):
            yield word + " "


class ListSink:
    def __init__(self) -> None:
        self.traces: list[AnswerTrace] = []

    def submit(self, trace: AnswerTrace) -> None:
        self.traces.append(trace)


def _insufficient(query: str, missing: str = "the departure date") -> Verdict:
    return Verdict(sufficient=False, missing=missing, search_query=query)


SUFFICIENT = Verdict(sufficient=True)


@pytest.fixture
def loop_on(monkeypatch):
    """The loop on with its defaults: two rounds, 30 s, Medium and High."""
    monkeypatch.setattr(settings, "agentic_retrieval_enabled", True)
    monkeypatch.setattr(settings, "agentic_max_rounds", 2)
    monkeypatch.setattr(settings, "agentic_time_budget_seconds", 30.0)
    monkeypatch.setattr(settings, "agentic_retrieval_modes", ["medium", "high"])


def _setup(verdicts, by_query=None, defaults=None, answer=None):
    clock = FakeClock()
    retriever = FakeRetriever(
        clock,
        defaults if defaults is not None else {"raw": [_doc("finance/budget.md")]},
        by_query,
    )
    judge = ScriptedJudge(clock, verdicts)
    answerer = RecordingAnswerer(clock, answer) if answer else RecordingAnswerer(clock)
    sink = ListSink()
    service = RagService(
        retriever=retriever,
        answerer=answerer,
        judge=judge,
        trace_sink=sink,
        trace_clock=clock,
    )
    return service, retriever, judge, answerer, sink


async def _streamed(service: RagService, mode: str = "medium", **kwargs):
    return [e async for e in service.stream(QUESTION, mode=mode, **kwargs)]


# --- off ------------------------------------------------------------------


async def test_off_by_default_no_check_is_made() -> None:
    """With the defaults nothing changes: one search, no check."""
    service, retriever, judge, answerer, _ = _setup([])

    response = await service.query(QUESTION, mode="medium")

    assert judge.seen == []
    assert retriever.calls == [("wiki", QUESTION), ("raw", QUESTION)]
    assert response.answer.startswith("You saved")


@pytest.mark.usefixtures("loop_on")
async def test_never_runs_in_fast_mode() -> None:
    """Fast mode is one search and one short answer, switch or not."""
    service, retriever, judge, _, _ = _setup([_insufficient("trip dates")])

    await service.query(QUESTION, mode="fast")
    events = await _streamed(service, mode="fast")

    assert judge.seen == []
    assert ("raw", "trip dates") not in retriever.calls
    assert all(e.data.get("stage") != "searching_again" for e in events)


# --- one round, then answer -------------------------------------------------


@pytest.mark.usefixtures("loop_on")
async def test_sufficient_context_is_answered_without_a_second_search() -> None:
    """The check passes: one extra model call, nothing else changes."""
    service, retriever, judge, answerer, sink = _setup([SUFFICIENT])

    await service.query(QUESTION, mode="medium")

    assert judge.seen == [["finance/budget.md"]]
    assert retriever.calls == [("wiki", QUESTION), ("raw", QUESTION)]
    assert answerer.contexts == [["finance/budget.md"]]
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    assert [(r.round, r.verdict, r.search_query_chars) for r in tier.rounds] == [
        (1, "sufficient", None)
    ]
    assert sink.traces[0].config["agentic_retrieval"] is True


@pytest.mark.usefixtures("loop_on")
async def test_insufficient_context_searches_again_and_answers_from_both() -> None:
    """The rewritten query searches the same tier; new passages are added."""
    service, retriever, judge, answerer, sink = _setup(
        [_insufficient("Japan trip departure date")],
        # The new passage holds the departure date the answer states, so it
        # is cited (#284 cites a further file only for a fact it holds).
        by_query={
            ("raw", "Japan trip departure date"): [
                _doc("travel/japan.md", text="Leave for Japan on 3 April.")
            ]
        },
    )

    response = await service.query(QUESTION, mode="medium")

    assert retriever.calls[-1] == ("raw", "Japan trip departure date")
    # Two rounds is the default cap: no second check after the new search.
    assert len(judge.seen) == 1
    assert answerer.contexts == [["finance/budget.md", "travel/japan.md"]]
    assert {s.file_path for s in response.sources} == {
        "finance/budget.md",
        "travel/japan.md",
    }
    trace = sink.traces[0]
    (tier,) = [t for t in trace.tiers if t.tier == "raw"]
    assert tier.passages == 2
    (check,) = tier.rounds
    assert check.verdict == "insufficient"
    # References only (#254): no ``missing`` text, the query as a fingerprint.
    assert check.search_query_chars == len("Japan trip departure date")
    assert check.search_query_hash is not None
    dumped = trace.model_dump_json()
    assert "departure" not in dumped and "missing" not in dumped
    assert check.added_passages == 1
    assert check.check_ms == 200.0
    assert [(p.file_path, p.round) for p in trace.passages] == [
        ("finance/budget.md", 1),
        ("travel/japan.md", 2),
    ]


@pytest.mark.usefixtures("loop_on")
async def test_query_and_stream_search_and_answer_the_same() -> None:
    """One code path: same searches, same context, same final answer."""
    plan = {("raw", "Japan trip"): [_doc("travel/japan.md")]}
    q_service, q_retriever, _, q_answerer, q_sink = _setup(
        [_insufficient("Japan trip")], by_query=plan
    )
    s_service, s_retriever, _, s_answerer, s_sink = _setup(
        [_insufficient("Japan trip")], by_query=plan
    )

    response = await q_service.query(QUESTION, mode="high")
    events = await _streamed(s_service, mode="high")

    assert q_retriever.calls == s_retriever.calls
    assert q_answerer.contexts == s_answerer.contexts
    assert events[-1].data["answer"] == response.answer
    assert events[-1].data["sources"] == [s.model_dump() for s in response.sources]
    q_tiers = [t.model_dump() for t in q_sink.traces[0].tiers]
    assert q_tiers == [t.model_dump() for t in s_sink.traces[0].tiers]


@pytest.mark.usefixtures("loop_on")
async def test_stream_says_searching_again_before_the_second_search() -> None:
    """A ``status`` event the UI shows; it comes before any token."""
    service, _, _, _, _ = _setup(
        [_insufficient("Japan trip")],
        by_query={("raw", "Japan trip"): [_doc("travel/japan.md")]},
    )

    events = await _streamed(service)

    stages = [e.data["stage"] for e in events if e.event == "status"]
    assert stages == ["searching", "searching_again", "answering"]
    first_token = next(i for i, e in enumerate(events) if e.event == "token")
    again = next(
        i for i, e in enumerate(events) if e.data.get("stage") == "searching_again"
    )
    assert again < first_token


# --- caps -------------------------------------------------------------------


@pytest.mark.usefixtures("loop_on")
async def test_round_cap_bounds_checks_and_searches(monkeypatch) -> None:
    """Three rounds: three searches of the tier, two checks, then the answer."""
    monkeypatch.setattr(settings, "agentic_max_rounds", 3)
    service, retriever, judge, answerer, _ = _setup(
        [_insufficient("q two"), _insufficient("q three"), _insufficient("q four")],
        by_query={
            ("raw", "q two"): [_doc("b.md")],
            ("raw", "q three"): [_doc("c.md")],
            ("raw", "q four"): [_doc("d.md")],
        },
    )

    await service.query(QUESTION, mode="medium")

    raw_searches = [q for ns, q in retriever.calls if ns == "raw"]
    assert raw_searches == [QUESTION, "q two", "q three"]
    assert len(judge.seen) == 2
    assert answerer.contexts == [["finance/budget.md", "b.md", "c.md"]]


@pytest.mark.usefixtures("loop_on")
async def test_no_search_starts_once_the_time_cap_has_passed(monkeypatch) -> None:
    """The check ends past the cap: answer without searching again."""
    monkeypatch.setattr(settings, "agentic_time_budget_seconds", 0.15)
    service, retriever, judge, answerer, sink = _setup([_insufficient("x")])
    original = retriever.retrieve

    async def slow_retrieve(*args, **kwargs):
        retriever.clock.advance(500)  # retrieval alone outlasts the cap
        return await original(*args, **kwargs)

    retriever.retrieve = slow_retrieve  # type: ignore[method-assign]

    await service.query(QUESTION, mode="medium")

    # The budget starts once the first tier has passages, so the check runs
    # (200 ms on the fake clock), but it ends past the 150 ms cap.
    assert len(judge.seen) == 1
    assert answerer.contexts == [["finance/budget.md"]]
    assert ("raw", "x") not in retriever.calls
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    assert [(r.verdict, r.search_query_chars) for r in tier.rounds] == [
        ("timeout", None)
    ]


@pytest.mark.usefixtures("loop_on")
async def test_a_check_that_outlasts_the_time_cap_is_abandoned(monkeypatch) -> None:
    """``asyncio.wait_for`` cuts the check off; the answer uses round 1."""
    monkeypatch.setattr(settings, "agentic_time_budget_seconds", 0.01)
    service, retriever, _, answerer, sink = _setup([])

    class HangingJudge:
        async def judge(self, question, docs, conversation_context=None):
            await asyncio.sleep(5)

    service.judge = HangingJudge()

    response = await service.query(QUESTION, mode="medium")

    assert response.answer.startswith("You saved")
    assert answerer.contexts == [["finance/budget.md"]]
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    assert [r.verdict for r in tier.rounds] == ["timeout"]


@pytest.mark.usefixtures("loop_on")
async def test_a_search_again_that_outlasts_the_time_cap_is_cut_off(
    monkeypatch,
) -> None:
    """A slow second search cannot run past the budget (#254).

    The budget runs on the fake clock (which the slow search never moves),
    so ``remaining()`` stays at the cap and only ``asyncio.wait_for`` can
    stop the hanging search, in real time.
    """
    monkeypatch.setattr(settings, "agentic_time_budget_seconds", 0.3)
    service, retriever, _, answerer, sink = _setup([_insufficient("slow query")])
    original = retriever.retrieve

    async def hanging_retrieve(question, top_k=5, namespace=None, file_paths=None):
        if question == "slow query":
            await asyncio.sleep(30)
        return await original(question, top_k, namespace, file_paths)

    retriever.retrieve = hanging_retrieve  # type: ignore[method-assign]
    started = time.monotonic()

    response = await service.query(QUESTION, mode="medium")

    assert time.monotonic() - started < 5
    assert response.answer.startswith("You saved")
    assert answerer.contexts == [["finance/budget.md"]]
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    (check,) = tier.rounds
    assert check.search_timed_out is True and check.added_passages == 0


@pytest.mark.usefixtures("loop_on")
async def test_a_failed_check_logs_no_model_output(caplog) -> None:
    """Exception type and a fixed reason only, at warning level (#254).

    A schema failure's message carries the raw model reply, which can quote
    passages; logs are not covered by the trace retention prune.
    """
    from pydantic import ValidationError

    from app.services.agentic_retrieval import Verdict

    leaked = "PASSAGE-TEXT the spare key is with Dana"
    try:
        Verdict.model_validate_json('{"oops": "' + leaked + '"}')
    except ValidationError as exc:
        failure = exc
    service, _, _, answerer, _ = _setup([failure])

    with caplog.at_level(logging.DEBUG):
        await service.query(QUESTION, mode="medium")

    assert answerer.contexts == [["finance/budget.md"]]
    records = [r for r in caplog.records if "Agentic check failed" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert "ValidationError" in records[0].getMessage()
    assert all("PASSAGE-TEXT" not in r.getMessage() for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.usefixtures("loop_on")
async def test_a_failing_check_answers_from_what_was_found() -> None:
    """A bad reply or a dead model never breaks the answer."""
    service, retriever, _, answerer, sink = _setup([ValueError("not JSON")])

    response = await service.query(QUESTION, mode="medium")

    assert response.answer.startswith("You saved")
    assert answerer.contexts == [["finance/budget.md"]]
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    assert [r.verdict for r in tier.rounds] == ["failed"]


@pytest.mark.usefixtures("loop_on")
@pytest.mark.parametrize("query", ["", "   ", QUESTION.upper()])
async def test_no_usable_query_means_no_second_search(query: str) -> None:
    """Empty, or the question again: searching would find the same passages."""
    service, retriever, judge, _, sink = _setup([_insufficient(query)])

    await service.query(QUESTION, mode="medium")

    assert [q for ns, q in retriever.calls if ns == "raw"] == [QUESTION]
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    assert [(r.verdict, r.search_query_chars) for r in tier.rounds] == [
        ("insufficient", None)
    ]


@pytest.mark.usefixtures("loop_on")
async def test_context_is_capped_however_many_rounds(monkeypatch) -> None:
    """Five rounds of new passages still send at most twice top-k."""
    monkeypatch.setattr(settings, "agentic_max_rounds", 5)
    many = [_doc("many.md", i) for i in range(10)]
    service, retriever, judge, answerer, _ = _setup(
        [_insufficient(f"q{i}") for i in range(4)],
        defaults={"raw": [_doc("first.md", i) for i in range(3)]},
        by_query={("raw", f"q{i}"): many for i in range(4)},
    )

    await service.query(QUESTION, mode="medium", top_k=3)

    # 3 found first, 3 more fill the cap of 6, the next search adds nothing.
    assert len(answerer.contexts[0]) == 6
    assert len(judge.seen) == 2


def _long_doc(path: str, chunk: int, score: float) -> Document:
    """A passage of a realistic chunk size (400 characters)."""
    doc = _doc(path, chunk)
    doc.page_content = ("Pump serviced, filters replaced. " * 13)[:400]
    doc.metadata["score"] = score
    return doc


@pytest.mark.usefixtures("loop_on")
async def test_merged_context_fits_the_model_context_size(monkeypatch) -> None:
    """``top_k`` 50 and two rounds cannot overflow ``LLM_NUM_CTX`` (#254).

    Measured on qwen3:14b at 8192: 100 such passages are about 48,000
    characters, and Ollama evaluated only 4,098 prompt tokens, silently
    dropping the rest. The merged context is cut to what fits, best scores
    kept, and both the check and the answer see the cut context.
    """
    from app.services.prompt_fence import passage_budget_chars

    monkeypatch.setattr(settings, "llm_num_ctx", 8192)
    first = [_long_doc("first.md", i, 0.9 - i / 1000) for i in range(50)]
    more = [_long_doc("more.md", i, 0.5 - i / 1000) for i in range(50)]
    service, _, judge, answerer, _ = _setup(
        [_insufficient("more please")],
        defaults={"raw": first},
        by_query={("raw", "more please"): more},
    )

    await service.query(QUESTION, top_k=50)

    budget = passage_budget_chars(QUESTION, None)
    sent = answerer.contexts[0]
    assert 0 < len(sent) < 100
    assert len(sent) * 400 <= budget
    assert len(judge.seen[0]) <= len(sent)
    # The better-scored first round is kept before the weaker second one.
    assert sent.count("first.md") == min(50, len(sent))


@pytest.mark.usefixtures("loop_on")
async def test_a_search_that_adds_nothing_ends_the_loop(monkeypatch) -> None:
    """Same passages again: no further check is worth a model call."""
    monkeypatch.setattr(settings, "agentic_max_rounds", 4)
    service, retriever, judge, _, sink = _setup(
        [_insufficient("other words"), _insufficient("more words")],
        by_query={("raw", "other words"): [_doc("finance/budget.md")]},
    )

    await service.query(QUESTION, mode="medium")

    assert len(judge.seen) == 1
    (tier,) = [t for t in sink.traces[0].tiers if t.tier == "raw"]
    assert tier.rounds[0].added_passages == 0


# --- the refusal contract and the tier walk ---------------------------------


@pytest.mark.usefixtures("loop_on")
async def test_refusal_after_the_last_round_is_the_exact_sentence() -> None:
    """Still nothing after searching again: the refusal, uncited."""
    service, _, _, _, sink = _setup(
        [_insufficient("anything"), _insufficient("anything")],
        by_query={("raw", "anything"): [_doc("misc/other.md")]},
        answer=REFUSAL,
    )

    response = await service.query(QUESTION, mode="medium")
    events = await _streamed(service)

    assert (response.answer, response.sources) == (REFUSAL, [])
    assert [e.event for e in events if e.event == "token"] == []
    assert (events[-1].data["answer"], events[-1].data["sources"]) == (REFUSAL, [])
    assert sink.traces[0].outcome == "refused"


@pytest.mark.usefixtures("loop_on")
async def test_rounds_are_shared_across_tiers() -> None:
    """A wiki tier that used the extra round leaves none for the raw tier."""
    wiki = [_doc("wiki/finance/budget.md", namespace="wiki")]
    service, retriever, judge, answerer, sink = _setup(
        [_insufficient("trip")],
        defaults={"wiki": wiki, "raw": [_doc("finance/budget.md")]},
        by_query={("wiki", "trip"): [_doc("wiki/travel/japan.md", namespace="wiki")]},
    )
    answers = iter([REFUSAL, "You saved $400."])

    def scripted(docs):
        answerer.contexts.append([d.metadata["file_path"] for d in docs])
        return next(answers)

    answerer._reply = scripted  # type: ignore[method-assign]

    await service.query(QUESTION, mode="medium")

    assert retriever.calls == [("wiki", QUESTION), ("wiki", "trip"), ("raw", QUESTION)]
    assert len(judge.seen) == 1
    assert answerer.contexts == [
        ["wiki/finance/budget.md", "wiki/travel/japan.md"],
        ["finance/budget.md"],
    ]
    tiers = {t.tier: t for t in sink.traces[0].tiers}
    assert len(tiers["wiki"].rounds) == 1
    assert tiers["raw"].rounds == []


@pytest.mark.usefixtures("loop_on")
async def test_artifact_tier_searches_again_inside_the_chat_files() -> None:
    """The artifact tier's second search is scoped like its first."""
    service, retriever, _, answerer, _ = _setup(
        [_insufficient("uploaded plan dates")],
        defaults={"raw": [_doc("uploads/plan.md")]},
        by_query={("raw", "uploaded plan dates"): [_doc("uploads/plan.md", 3)]},
    )

    await service.query(QUESTION, mode="medium", artifact_files=["uploads/plan.md"])

    again = [q for ns, q in retriever.calls if q == "uploaded plan dates"]
    # Like round 1: one scoped search plus one global top-up.
    assert len(again) == 2
    assert answerer.contexts[0] == ["uploads/plan.md", "uploads/plan.md"]


@pytest.mark.usefixtures("loop_on")
async def test_empty_tiers_are_not_checked() -> None:
    """Nothing retrieved means nothing to judge: the refusal, no model call."""
    service, _, judge, answerer, _ = _setup([], defaults={})

    response = await service.query(QUESTION, mode="medium")

    assert response.answer == REFUSAL
    assert judge.seen == []
    assert answerer.contexts == []


@pytest.mark.usefixtures("loop_on")
async def test_the_check_sees_the_conversation_context() -> None:
    """A follow-up question is judged with the turns it refers to."""
    service, _, _, _, _ = _setup([])
    seen: list[str | None] = []

    class Judge:
        async def judge(self, question, docs, conversation_context=None):
            seen.append(conversation_context)
            return SUFFICIENT

    service.judge = Judge()

    await service.query(QUESTION, mode="medium", conversation_context="User: hi")

    assert seen == ["User: hi"]
