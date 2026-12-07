"""Record why an answer came out the way it did (#184), in memory.

One :class:`TraceRecorder` follows one question through ``RagService``: the
tiers it tried, the passages each returned, what the model did with them,
and how long each stage took. :meth:`TraceRecorder.build` turns that into an
:class:`~app.models.schemas.AnswerTrace`; storing it is someone else's job
(:mod:`app.services.trace_store`), so this module touches neither the
database nor the model and is tested with a fake clock.

Load-bearing decisions:

* **References, not copies.** A passage is kept as namespace, path, page,
  chunk index, score, rank and cited. Its text is never read, so a file
  deleted from a source (#175) does not live on inside old traces.
* **Exclusive stage times.** Stages can nest: retrieval embeds the question
  before it searches. A nested stage's time is subtracted from its parent,
  so ``embed + retrieve + hyde + generate`` adds up to the total instead of
  counting the embedding twice.
* **Stages reachable without plumbing.** Retrieval code calls
  :func:`trace_stage`, which finds the active recorder through a
  ``ContextVar`` set by :meth:`TraceRecorder.active` around one retrieval
  call, and does nothing when no trace is active. That keeps the
  ``Retriever`` protocol, and every fake that implements it, unchanged.
"""

import hashlib
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, ContextManager, Literal
from uuid import UUID, uuid4

from langchain_core.documents import Document

from app.core.config import settings
from app.models.schemas import (
    AnswerTrace,
    QuerySource,
    TraceOutcome,
    TracePassage,
    TraceRound,
    TraceTier,
    TraceTierName,
    TraceTierResult,
    TraceTimings,
    TraceVerdict,
)
from app.services.agentic_retrieval import loop_enabled

#: The timed stages. ``hyde`` only runs when ``HYDE_ENABLED``.
StageName = Literal["hyde", "embed", "retrieve", "generate"]
TierResult = TraceTierResult

# The recorder whose retrieval call is in progress; see trace_stage().
_active: ContextVar["TraceRecorder | None"] = ContextVar(
    "active_answer_trace", default=None
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _file_path(doc: Document) -> str:
    """Default citation key: the passage's own path."""
    return str(doc.metadata.get("file_path", "unknown"))


def trace_stage(name: StageName) -> ContextManager[None]:
    """Time ``name`` on the active trace, or do nothing if there is none."""
    recorder = _active.get()
    return recorder.stage(name) if recorder is not None else nullcontext()


@dataclass
class _TierRun:
    """One retrieved tier while the question is still being answered."""

    tier: TraceTierName
    docs: list[Document]
    # ``unfinished`` until the model refuses or answers from it; it stays
    # that way if the answer failed or the stream was closed mid-tier.
    result: TierResult
    # The agentic round each passage of ``docs`` came from (#171).
    doc_rounds: list[int] = field(default_factory=list)
    rounds: list[TraceRound] = field(default_factory=list)


@dataclass
class _Clock:
    """Stage bookkeeping: totals per stage and a stack of nested child time."""

    totals: dict[str, float] = field(default_factory=dict)
    children: list[float] = field(default_factory=list)


#: Hex digits of SHA-256 kept per query: enough to tell queries apart in
#: one trace, too few to be a useful lookup key for the text.
QUERY_HASH_DIGITS = 12


def query_fingerprint(query: str | None) -> tuple[int | None, str | None]:
    """A model-written query as ``(characters, short hash)``, never its text.

    Used for agentic rounds (#254) and for scrubbing rounds stored before.
    ``None`` (no search followed) gives ``(None, None)``.
    """
    if query is None:
        return None, None
    digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:QUERY_HASH_DIGITS]
    return len(query), digest


class TraceRecorder:
    """Collects one question's trace; see the module docstring."""

    def __init__(
        self,
        question: str,
        mode: str,
        top_k: int,
        *,
        streamed: bool,
        enabled: bool = True,
        clock: Callable[[], float] = time.perf_counter,
        now: Callable[[], datetime] = _utcnow,
        cite_key: Callable[[Document], str] = _file_path,
    ) -> None:
        """Start the trace: the total time runs from here.

        Args:
            question: The user's question, as answered.
            mode: ``fast``, ``medium`` or ``high``.
            top_k: Passages retrieved per tier.
            streamed: Whether this is ``POST /query/stream``.
            enabled: ``False`` when tracing is off (``trace_id`` is ``None``).
            clock: Monotonic seconds (``perf_counter``); tests inject one.
            now: Wall-clock time for ``created_at``.
            cite_key: Maps a passage to the file path its citation would
                carry (wiki pages cite their original), to decide ``cited``.
        """
        self._id = uuid4()
        self.enabled = enabled
        self._question, self._mode, self._top_k = question, mode, top_k
        self._streamed = streamed
        self._clock = clock
        self._started = clock()
        self._created_at = now()
        self._cite_key = cite_key
        self._stages = _Clock()
        self._first_token_ms: float | None = None
        self._tiers: list[_TierRun] = []
        self._cited: set[str] = set()
        self._outcome: TraceOutcome | None = None
        self._error: str | None = None

    @property
    def trace_id(self) -> UUID | None:
        """The id the API returns, or ``None`` when tracing is off."""
        return self._id if self.enabled else None

    def _elapsed_ms(self) -> float:
        return (self._clock() - self._started) * 1000

    @contextmanager
    def stage(self, name: StageName) -> Iterator[None]:
        """Time the block as ``name``, excluding any stage nested inside it."""
        start = self._clock()
        self._stages.children.append(0.0)
        try:
            yield
        finally:
            elapsed = (self._clock() - start) * 1000
            nested = self._stages.children.pop()
            totals = self._stages.totals
            totals[name] = totals.get(name, 0.0) + elapsed - nested
            if self._stages.children:
                self._stages.children[-1] += elapsed

    @contextmanager
    def active(self) -> Iterator[None]:
        """Make this the trace :func:`trace_stage` reports to, for the block.

        Wrap a single awaited call: set and reset happen in the same step
        of the caller, so it is safe inside async generators too.
        """
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)

    def mark_first_token(self) -> None:
        """Note when the first visible token went out; later calls are ignored."""
        if self._first_token_ms is None:
            self._first_token_ms = self._elapsed_ms()

    def add_tier(self, tier: TraceTierName, docs: list[Document]) -> None:
        """A tier was retrieved; an empty one is recorded as ``empty``."""
        result: TierResult = "unfinished" if docs else "empty"
        self._tiers.append(_TierRun(tier, list(docs), result, [1] * len(docs)))

    def add_round(
        self,
        *,
        verdict: TraceVerdict,
        search_query: str | None,
        check_ms: float,
    ) -> None:
        """An agentic check judged the latest tier's passages (#171).

        ``search_query`` is stored only as :func:`query_fingerprint` (#254).
        """
        if not self._tiers:
            return
        run = self._tiers[-1]
        chars, digest = query_fingerprint(search_query)
        run.rounds.append(
            TraceRound(
                round=len(run.rounds) + 1,
                verdict=verdict,
                search_query_chars=chars,
                search_query_hash=digest,
                check_ms=round(check_ms, 1),
            )
        )

    def mark_search_timed_out(self) -> None:
        """The search after the latest check ran out of time budget (#254)."""
        if self._tiers and self._tiers[-1].rounds:
            self._tiers[-1].rounds[-1].search_timed_out = True

    def extend_tier(self, added: list[Document]) -> None:
        """The search after the latest check added ``added`` to the tier."""
        if not self._tiers or not self._tiers[-1].rounds:
            return
        run = self._tiers[-1]
        last = run.rounds[-1]
        last.added_passages = len(added)
        run.docs.extend(added)
        run.doc_rounds.extend([last.round + 1] * len(added))

    def tier_refused(self) -> None:
        """The model refused from the most recent tier; the next is tried."""
        if self._tiers:
            self._tiers[-1].result = "refused"

    def record_answer(self, sources: list[QuerySource]) -> None:
        """The most recent tier answered, citing ``sources``."""
        if self._tiers:
            self._tiers[-1].result = "answered"
        self._cited = {source.file_path for source in sources}
        self._outcome = "answered"

    def record_refusal(self) -> None:
        """Every tier was empty or refused: the answer is the refusal."""
        self._outcome = "refused"

    def record_greeting(self) -> None:
        """Small talk got the canned reply; nothing was retrieved."""
        self._outcome = "greeting"

    def record_error(self, exc: BaseException) -> None:
        """The answer failed; keep the exception type, not its message."""
        if self._outcome is None:
            self._outcome = "error"
            self._error = type(exc).__name__

    def record_stopped(self) -> None:
        """The client closed the stream; ignored once an outcome exists."""
        if self._outcome is None:
            self._outcome = "stopped"

    def _passages(self, run: _TierRun) -> list[TracePassage]:
        answered = run.result == "answered"
        return [
            TracePassage(
                tier=run.tier,
                namespace=str(doc.metadata.get("namespace", "raw")),
                file_path=_file_path(doc),
                page_number=doc.metadata.get("page_number"),
                chunk_index=doc.metadata.get("chunk_index"),
                score=doc.metadata.get("score"),
                rank=rank,
                cited=answered and self._cite_key(doc) in self._cited,
                round=found_in,
            )
            for rank, (doc, found_in) in enumerate(
                zip(run.docs, run.doc_rounds, strict=True), start=1
            )
        ]

    def _timings(self) -> TraceTimings:
        totals = {name: round(ms, 1) for name, ms in self._stages.totals.items()}
        return TraceTimings(
            hyde_ms=totals.get("hyde"),
            embed_ms=totals.get("embed", 0.0),
            retrieve_ms=totals.get("retrieve", 0.0),
            generate_ms=totals.get("generate", 0.0),
            first_token_ms=(
                round(self._first_token_ms, 1)
                if self._first_token_ms is not None
                else None
            ),
            total_ms=round(self._elapsed_ms(), 1),
        )

    def build(self) -> AnswerTrace:
        """The finished trace; an unfinished one is recorded as ``stopped``."""
        outcome = self._outcome or "stopped"
        answered = next((r for r in self._tiers if r.result == "answered"), None)
        return AnswerTrace(
            id=self._id,
            created_at=self._created_at,
            streamed=self._streamed,
            outcome=outcome,
            answer_tier=answered.tier if answered else None,
            refused=outcome == "refused",
            wiki_refused=any(
                r.tier == "wiki" and r.result == "refused" for r in self._tiers
            ),
            error=self._error,
            tiers=[
                TraceTier(
                    tier=r.tier, passages=len(r.docs), result=r.result, rounds=r.rounds
                )
                for r in self._tiers
            ],
            passages=[p for run in self._tiers for p in self._passages(run)],
            timings=self._timings(),
            config=_config_snapshot(self._mode),
            question=self._question,
            mode=self._mode,
            top_k=self._top_k,
        )


def _config_snapshot(mode: str) -> dict[str, Any]:
    """The switches that change retrieval, as they were for this answer.

    ``agentic_retrieval`` is whether the loop could run for *this* question
    (switch on and the mode listed), not just the master switch (#171).
    """
    return {
        "hybrid_search": settings.hybrid_search_enabled,
        "hyde": settings.hyde_enabled,
        "llm_model": settings.llm_model,
        "embed_model": settings.embed_model,
        "retrieval_min_score": settings.retrieval_min_score,
        "agentic_retrieval": loop_enabled(mode),
        "agentic_max_rounds": settings.agentic_max_rounds,
    }
