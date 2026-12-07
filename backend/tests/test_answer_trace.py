"""The in-memory answer trace recorder (#184).

:class:`~app.services.answer_trace.TraceRecorder` is the pure half of answer
tracing: it times stages, remembers which tiers were tried and which
passages they returned, and builds one :class:`AnswerTrace`. It touches no
database and no model, so every rule is pinned here with a fake clock:

* stage times are *exclusive*: a nested stage (embedding inside retrieval)
  is subtracted from its parent, so the stages add up to the total;
* passages are references (namespace, path, chunk index, score, rank,
  cited), never text;
* a refusal, a wiki-tier answer and a raw fallback produce different traces.
"""

import hashlib

import pytest
from langchain_core.documents import Document

from app.models.schemas import QuerySource
from app.services.answer_trace import TraceRecorder, trace_stage


class FakeClock:
    """A ``perf_counter`` stand-in that only moves when a test says so."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000


def _doc(path: str, namespace: str = "raw", score: float = 0.9, index: int = 0):
    """One retrieved chunk; its text must never reach the trace."""
    return Document(
        page_content=f"PASSAGE-TEXT OF {path}",
        metadata={
            "file_path": path,
            "namespace": namespace,
            "score": score,
            "page_number": 1,
            "chunk_index": index,
        },
    )


def _recorder(clock: FakeClock, **kwargs) -> TraceRecorder:
    return TraceRecorder("Where do I live?", "fast", 5, clock=clock, **kwargs)


def test_stages_are_exclusive_and_add_up_to_the_total() -> None:
    """Embedding inside retrieval counts once, so the stages sum to total."""
    clock = FakeClock()
    trace = _recorder(clock, streamed=False)
    with trace.stage("hyde"):
        clock.advance(40)
    with trace.stage("retrieve"), trace.active():
        clock.advance(5)
        with trace_stage("embed"):
            clock.advance(30)
        clock.advance(10)
    with trace.stage("generate"):
        clock.advance(200)
    trace.record_refusal()

    timings = trace.build().timings

    assert timings.hyde_ms == 40
    assert timings.embed_ms == 30
    assert timings.retrieve_ms == 15
    assert timings.generate_ms == 200
    assert timings.total_ms == 285
    parts = [timings.hyde_ms, timings.embed_ms, timings.retrieve_ms]
    assert sum(parts) + timings.generate_ms == pytest.approx(timings.total_ms)


def test_repeated_stages_accumulate() -> None:
    """Two tiers retrieved means two retrieve spans summed into one figure."""
    clock = FakeClock()
    trace = _recorder(clock, streamed=False)
    for _ in range(2):
        with trace.stage("retrieve"):
            clock.advance(7)
    trace.record_refusal()

    assert trace.build().timings.retrieve_ms == 14


def test_unused_stages_are_zero_and_hyde_is_null_when_not_run() -> None:
    """``hyde_ms`` is null when HyDE never ran, so "off" reads as off."""
    trace = _recorder(FakeClock(), streamed=False)
    trace.record_greeting()

    timings = trace.build().timings

    assert timings.hyde_ms is None
    assert timings.first_token_ms is None
    assert (timings.embed_ms, timings.retrieve_ms, timings.generate_ms) == (0, 0, 0)


def test_trace_stage_is_a_no_op_outside_an_active_trace() -> None:
    """Retrieval code can always call ``trace_stage``; nothing breaks."""
    with trace_stage("embed"):
        pass


def test_first_token_is_time_since_start_and_kept_once() -> None:
    """Time to first visible token; later tokens do not move it."""
    clock = FakeClock()
    trace = _recorder(clock, streamed=True)
    with trace.stage("generate"):
        clock.advance(120)
        trace.mark_first_token()
        clock.advance(80)
        trace.mark_first_token()
    trace.record_refusal()

    timings = trace.build().timings

    assert timings.first_token_ms == 120
    assert timings.generate_ms == 200


def test_wiki_answer_records_passages_as_references() -> None:
    """Rank, score and cited are per passage; the text is not stored."""
    trace = _recorder(FakeClock(), streamed=False)
    docs = [
        _doc("wiki/notes/home.md", "wiki", 0.82, 0),
        _doc("wiki/notes/work.md", "wiki", 0.41, 3),
    ]
    trace.add_tier("wiki", docs)
    trace.record_answer([QuerySource(file_path="wiki/notes/home.md")])

    built = trace.build()

    assert built.outcome == "answered"
    assert built.answer_tier == "wiki"
    assert built.refused is False
    assert built.wiki_refused is False
    assert [t.model_dump() for t in built.tiers] == [
        {"tier": "wiki", "passages": 2, "result": "answered", "rounds": []}
    ]
    first, second = built.passages
    assert first.model_dump() == {
        "tier": "wiki",
        "namespace": "wiki",
        "file_path": "wiki/notes/home.md",
        "page_number": 1,
        "chunk_index": 0,
        "score": 0.82,
        "rank": 1,
        "cited": True,
        "round": 1,
    }
    assert (second.rank, second.cited) == (2, False)
    assert "PASSAGE-TEXT" not in built.model_dump_json()


def test_cited_uses_the_citation_key() -> None:
    """Wiki passages cite the original file; the key function maps them."""
    trace = _recorder(
        FakeClock(),
        streamed=False,
        cite_key=lambda doc: doc.metadata["file_path"].removeprefix("wiki/"),
    )
    trace.add_tier("wiki", [_doc("wiki/notes/home.md", "wiki")])
    trace.record_answer([QuerySource(file_path="notes/home.md", namespace="wiki")])

    assert trace.build().passages[0].cited is True


def test_raw_fallback_after_wiki_refusal_is_distinguishable() -> None:
    """The wiki tier refused, then raw answered: both visible in the trace."""
    trace = _recorder(FakeClock(), streamed=False)
    trace.add_tier("wiki", [_doc("wiki/a.md", "wiki")])
    trace.tier_refused()
    trace.add_tier("raw", [_doc("notes/a.md"), _doc("notes/b.md", index=4)])
    trace.record_answer([QuerySource(file_path="notes/a.md")])

    built = trace.build()

    assert (built.outcome, built.answer_tier, built.wiki_refused) == (
        "answered",
        "raw",
        True,
    )
    assert [(t.tier, t.result) for t in built.tiers] == [
        ("wiki", "refused"),
        ("raw", "answered"),
    ]
    assert [(p.tier, p.rank, p.cited) for p in built.passages] == [
        ("wiki", 1, False),
        ("raw", 1, True),
        ("raw", 2, False),
    ]


def test_refusal_is_distinguishable() -> None:
    """Every tier refused or was empty: refused, no tier, nothing cited."""
    trace = _recorder(FakeClock(), streamed=False)
    trace.add_tier("wiki", [])
    trace.add_tier("raw", [_doc("notes/a.md")])
    trace.tier_refused()
    trace.record_refusal()

    built = trace.build()

    assert (built.outcome, built.answer_tier, built.refused) == ("refused", None, True)
    assert built.wiki_refused is False  # wiki was empty, not a refusal
    assert [(t.tier, t.result) for t in built.tiers] == [
        ("wiki", "empty"),
        ("raw", "refused"),
    ]
    assert not any(p.cited for p in built.passages)


def test_error_keeps_the_exception_type_not_its_message() -> None:
    """The message can name hosts or internals; the type is enough to debug."""
    trace = _recorder(FakeClock(), streamed=True)
    trace.record_error(ConnectionError("http://internal-host:11434 refused"))

    built = trace.build()

    assert (built.outcome, built.error) == ("error", "ConnectionError")
    assert "internal-host" not in built.model_dump_json()


def test_stopped_never_overwrites_a_finished_outcome() -> None:
    """Closing a stream after ``done`` must not relabel an answer."""
    trace = _recorder(FakeClock(), streamed=True)
    trace.add_tier("raw", [_doc("notes/a.md")])
    trace.record_answer([QuerySource(file_path="notes/a.md")])
    trace.record_stopped()

    assert trace.build().outcome == "answered"


def test_unfinished_trace_builds_as_stopped() -> None:
    """A stream closed mid-answer is recorded as stopped."""
    trace = _recorder(FakeClock(), streamed=True)
    trace.record_stopped()

    assert trace.build().outcome == "stopped"


def test_trace_carries_request_and_config() -> None:
    """Mode, top-k and the retrieval switches explain a run without the env."""
    trace = _recorder(FakeClock(), streamed=True)
    trace.record_greeting()

    built = trace.build()

    assert (built.question, built.mode, built.top_k, built.streamed) == (
        "Where do I live?",
        "fast",
        5,
        True,
    )
    assert set(built.config) == {
        "hybrid_search",
        "hyde",
        "llm_model",
        "embed_model",
        "retrieval_min_score",
        "agentic_retrieval",
        "agentic_max_rounds",
    }
    assert built.config["agentic_retrieval"] is False  # off by default (#171)
    assert built.created_at.tzinfo is not None


def test_disabled_recorder_has_no_trace_id() -> None:
    """With tracing off the API returns ``trace_id: null``."""
    assert _recorder(FakeClock(), streamed=False, enabled=False).trace_id is None
    assert _recorder(FakeClock(), streamed=False).trace_id is not None


# --- agentic retrieval rounds (#171) ----------------------------------------


def test_rounds_are_recorded_on_their_tier_with_the_passages_they_added() -> None:
    """A check that searched again: verdict, query fingerprint, timing, passages.

    The query is model-written from the passages, so the round keeps only
    its length and a short hash, never the text, and no ``missing`` field
    at all (#254): a trace holds references, not document content.
    """
    trace = _recorder(FakeClock(), streamed=False)
    trace.add_tier("raw", [_doc("a.md"), _doc("b.md")])
    trace.add_round(
        verdict="insufficient", search_query="insurance renewal date", check_ms=812.4
    )
    trace.extend_tier([_doc("c.md")])
    trace.add_round(verdict="sufficient", search_query=None, check_ms=5)
    trace.record_answer(
        [QuerySource(file_path="c.md", score=0.9, page_number=1, chunk_index=0)]
    )

    built = trace.build()

    (tier,) = built.tiers
    assert tier.passages == 3
    expected_hash = hashlib.sha256(b"insurance renewal date").hexdigest()[:12]
    assert [r.model_dump() for r in tier.rounds] == [
        {
            "round": 1,
            "verdict": "insufficient",
            "search_query_chars": 22,
            "search_query_hash": expected_hash,
            "search_timed_out": False,
            "added_passages": 1,
            "check_ms": 812.4,
        },
        {
            "round": 2,
            "verdict": "sufficient",
            "search_query_chars": None,
            "search_query_hash": None,
            "search_timed_out": False,
            "added_passages": 0,
            "check_ms": 5.0,
        },
    ]
    assert "insurance" not in built.model_dump_json()
    assert [(p.file_path, p.round, p.rank) for p in built.passages] == [
        ("a.md", 1, 1),
        ("b.md", 1, 2),
        ("c.md", 2, 3),
    ]
    assert [p.cited for p in built.passages] == [False, False, True]


def test_query_fingerprint_is_length_and_short_hash() -> None:
    """Same query, same fingerprint; the text cannot be read back from it."""
    from app.services.answer_trace import query_fingerprint

    assert query_fingerprint(None) == (None, None)
    chars, digest = query_fingerprint("Japan trip departure")
    assert chars == 20 and len(digest) == 12
    assert query_fingerprint("Japan trip departure") == (chars, digest)
    assert query_fingerprint("Japan trip return")[1] != digest


def test_a_search_cut_off_by_the_time_cap_is_marked_on_its_round() -> None:
    """The search after a check ran out of budget (#254): said on the round."""
    trace = _recorder(FakeClock(), streamed=False)
    trace.add_tier("raw", [_doc("a.md")])
    trace.add_round(verdict="insufficient", search_query="x y", check_ms=3)
    trace.mark_search_timed_out()
    trace.record_refusal()

    (check,) = trace.build().tiers[0].rounds
    assert check.search_timed_out is True
    assert check.added_passages == 0


def test_a_tier_without_a_check_has_no_rounds() -> None:
    """With the loop off the trace reads exactly as before."""
    trace = _recorder(FakeClock(), streamed=False)
    trace.add_tier("raw", [_doc("a.md")])
    trace.record_refusal()
    built = trace.build()
    assert built.tiers[0].rounds == []
    assert built.passages[0].round == 1


def test_rounds_without_a_tier_are_ignored() -> None:
    """Defensive: nothing to attach to, nothing recorded, no crash."""
    trace = _recorder(FakeClock(), streamed=False)
    trace.add_round(verdict="failed", search_query=None, check_ms=1)
    trace.mark_search_timed_out()
    trace.extend_tier([_doc("a.md")])
    trace.record_refusal()
    assert trace.build().tiers == []
