"""Store, link and prune answer traces (#184).

``RagService`` records a trace in memory
(:mod:`app.services.answer_trace`); this module is everything that happens
to it in Postgres afterwards.

Load-bearing decisions:

* **Off the answer's path.** :meth:`TraceWriter.submit` only schedules the
  INSERT as a task and returns, so a slow or broken database can neither
  delay nor fail an answer. A failed write is logged and dropped. The trace
  id is generated before the write, which is why the API can return it at
  once.
* **Linking waits for the write.** The frontend saves the assistant
  message moments after the answer arrives, possibly before the INSERT has
  run. :meth:`TraceWriter.wait_for` lets ``POST /conversations/{id}/
  messages`` wait (briefly, bounded) for that one pending write before
  :func:`link_trace` sets the conversation and message on the row.
* **Bounded by a clock, not by row count.** :func:`prune_traces` deletes
  every trace older than ``TRACE_RETENTION_DAYS``; ``0`` keeps nothing, which
  is how switching tracing off also clears what was stored.
  :class:`TracePruner` runs it once at startup and then every
  ``TRACE_PRUNE_INTERVAL_MINUTES``, fail-soft, with an injectable clock and
  sleep, mirroring :class:`~app.services.reminder_scheduler.ReminderScheduler`.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import String, cast, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.jobs import SingletonTask
from app.models.answer_trace import AnswerTraceRecord
from app.models.schemas import AnswerTrace
from app.services.answer_trace import query_fingerprint

logger = logging.getLogger(__name__)

#: Longest a message save waits for its trace's pending INSERT (seconds).
#: A local INSERT takes milliseconds; this only bounds a stuck database.
TRACE_WRITE_WAIT_SECONDS = 2.0


class _SessionFactory(Protocol):
    """The slice of ``AsyncSessionLocal`` used here (for test fakes)."""

    def __call__(self) -> Any: ...


def _default_session_factory() -> Any:
    """``AsyncSessionLocal()``, imported lazily so importing has no engine."""
    from app.core.database import AsyncSessionLocal

    return AsyncSessionLocal()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def trace_record(trace: AnswerTrace) -> AnswerTraceRecord:
    """Map a finished trace onto its row (links are set later, if ever)."""
    data = trace.model_dump(mode="json", exclude={"timings", "id", "created_at"})
    return AnswerTraceRecord(
        id=trace.id,
        created_at=trace.created_at,
        **data,
        **trace.timings.model_dump(),
    )


class TraceWriter:
    """Writes traces from background tasks; never raises to its caller."""

    def __init__(self, session_factory: _SessionFactory | None = None) -> None:
        """Args: session_factory: async session context factory (tests fake it)."""
        self._session_factory = session_factory or _default_session_factory
        self._pending: dict[UUID, asyncio.Task[None]] = {}

    def submit(self, trace: AnswerTrace) -> None:
        """Schedule the INSERT and return at once (the ``TraceSink`` method)."""
        task = asyncio.create_task(self._write(trace))
        self._pending[trace.id] = task
        task.add_done_callback(lambda _: self._pending.pop(trace.id, None))

    async def _write(self, trace: AnswerTrace) -> None:
        """Insert one trace; any failure is logged and swallowed."""
        try:
            async with self._session_factory() as session, session.begin():
                session.add(trace_record(trace))
        except Exception as exc:
            # The error type only (#258): a database error's text and
            # traceback can carry the statement's bound parameters, which
            # include the question.
            logger.warning(
                "Answer trace %s not saved: %s", trace.id, type(exc).__name__
            )

    async def wait_for(
        self, trace_id: UUID, timeout: float = TRACE_WRITE_WAIT_SECONDS
    ) -> None:
        """Wait (at most ``timeout``) for ``trace_id``'s pending write, if any."""
        task = self._pending.get(trace_id)
        if task is None:
            return
        try:
            await asyncio.wait({task}, timeout=timeout)
        except Exception:  # e.g. a task left over from another event loop
            logger.debug("Could not wait for answer trace %s", trace_id)

    async def drain(self) -> None:
        """Wait for every pending write (app shutdown and tests)."""
        pending = list(self._pending.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


#: The process-wide writer ``POST /query`` and ``/query/stream`` use.
trace_writer = TraceWriter()


def trace_sink() -> TraceWriter | None:
    """The sink for new traces, or ``None`` when ``TRACE_RETENTION_DAYS=0``."""
    return trace_writer if settings.trace_retention_days > 0 else None


async def link_trace(
    session: AsyncSession, trace_id: UUID, conversation_id: UUID, message_id: UUID
) -> bool:
    """Attach an unlinked trace to its saved assistant message.

    Runs in the caller's transaction. A trace that does not exist (tracing
    off, write failed, already pruned) or is already linked is left alone.

    Returns:
        Whether a trace was linked.
    """
    result = await session.execute(
        update(AnswerTraceRecord)
        .where(AnswerTraceRecord.id == trace_id, AnswerTraceRecord.message_id.is_(None))
        .values(conversation_id=conversation_id, message_id=message_id)
    )
    return bool(getattr(result, "rowcount", 0))


async def prune_traces(
    session: AsyncSession, now: datetime, retention_days: int
) -> int:
    """Delete traces older than ``retention_days``; return how many went.

    The caller owns the transaction. ``retention_days=0`` deletes them all.

    Raises:
        ValueError: If ``now`` is naive (it is compared to a timestamptz).
    """
    if now.tzinfo is None:
        raise ValueError("prune_traces: `now` must be timezone-aware (UTC)")
    cutoff = now - timedelta(days=retention_days)
    result = await session.execute(
        delete(AnswerTraceRecord).where(AnswerTraceRecord.created_at <= cutoff)
    )
    return int(getattr(result, "rowcount", 0) or 0)


#: Round keys #171 stored that hold model-written text (#254).
_TEXT_ROUND_KEYS = ('"missing"', '"search_query"')


def _scrubbed_round(stored: dict[str, Any]) -> dict[str, Any]:
    """One stored round without ``missing``, its query as a fingerprint."""
    clean = {k: v for k, v in stored.items() if k not in ("missing", "search_query")}
    if "search_query" in stored:
        chars, digest = query_fingerprint(stored["search_query"])
        clean["search_query_chars"], clean["search_query_hash"] = chars, digest
    return clean


def _scrubbed_tiers(tiers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every tier with its rounds scrubbed; tiers without rounds unchanged."""
    return [
        {**tier, "rounds": [_scrubbed_round(r) for r in tier["rounds"]]}
        if tier.get("rounds")
        else tier
        for tier in tiers
    ]


async def scrub_round_text(session: AsyncSession) -> int:
    """Strip model-written text from rounds stored before #254; return rows changed.

    Traces written by #171 kept the check's ``missing`` sentence and its
    ``search_query`` inside the ``tiers`` JSONB column. This removes the
    first and turns the second into the length and hash new rounds carry,
    so no migration is needed. Only rows whose JSON mentions one of the two
    keys are read; after one pass there are none, so later passes are a
    single cheap query. The caller owns the transaction.
    """
    as_text = cast(AnswerTraceRecord.tiers, String)
    rows = await session.execute(
        select(AnswerTraceRecord.id, AnswerTraceRecord.tiers).where(
            or_(*(as_text.contains(key) for key in _TEXT_ROUND_KEYS))
        )
    )
    changed = 0
    for trace_id, tiers in rows.all():
        clean = _scrubbed_tiers(tiers)
        if clean != tiers:
            await session.execute(
                update(AnswerTraceRecord)
                .where(AnswerTraceRecord.id == trace_id)
                .values(tiers=clean)
            )
            changed += 1
    return changed


class TracePruner:
    """Runs :func:`prune_traces` at startup and then on an interval."""

    def __init__(
        self,
        session_factory: _SessionFactory,
        *,
        interval_seconds: float | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Build a pruner.

        Args:
            session_factory: ``AsyncSessionLocal`` (or a fake), one per pass.
            interval_seconds: Seconds between passes; defaults to
                ``TRACE_PRUNE_INTERVAL_MINUTES``.
            clock: The aware "now" each pass prunes against.
            sleep: Awaitable wait between passes (tests inject a fake).
        """
        self._session_factory = session_factory
        self.interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else settings.trace_prune_interval_minutes * 60
        )
        self._clock = clock
        self._sleep = sleep

    async def tick(self) -> int:
        """One committed pass; the retention setting is read every time.

        The pass also scrubs model-written round text left by #171 traces
        (:func:`scrub_round_text`, #254), so the first pass at startup
        cleans old rows. Returns how many traces were deleted.
        """
        async with self._session_factory() as session, session.begin():
            removed = await prune_traces(
                session, self._clock(), settings.trace_retention_days
            )
            scrubbed = await scrub_round_text(session)
        if removed:
            logger.info("Pruned %d answer trace(s)", removed)
        if scrubbed:
            logger.info("Scrubbed agentic round text from %d trace(s)", scrubbed)
        return removed

    async def run_forever(self) -> None:
        """Prune, sleep, repeat; a failing pass is logged, not fatal."""
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Answer trace pruning failed; retrying next pass")
            await self._sleep(self.interval_seconds)


# --- lifespan wiring --------------------------------------------------------

_pruner_task = SingletonTask()


def start_prune_loop() -> None:
    """Start the prune loop (app startup); its first pass runs at once."""
    _pruner_task.ensure(TracePruner(_default_session_factory).run_forever)


async def stop() -> None:
    """Stop the prune loop and flush pending trace writes (app shutdown)."""
    await _pruner_task.cancel_and_wait()
    await trace_writer.drain()
