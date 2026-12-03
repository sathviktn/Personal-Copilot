"""Gmail pipeline processor: sync → pre-filter → extractor → planner (#132).

This is the :data:`~app.services.gmail_sync.MessageProcessor` a real
install plugs into :class:`~app.services.gmail_sync.GmailSyncService`.
It chains the pieces that shipped as separate PRs into the end-to-end
path of ``docs/proactive-assistant.md`` §2–§5::

    GmailMessage
      → bill_prefilter.prefilter(EmailMessageInput)   (#75; stop if not a candidate)
      → FactExtractor.extract(ExtractionInput)        (#76; one local LLM call)
      → fact_extractor.save_fact(...)                 (#76; nothing for none/rejected)
      → ReminderPlanner.plan(session, fact_id)        (#77; one deduped reminder)

Load-bearing decisions:

* **Exceptions from the extractor propagate.** The sync only advances
  its history cursor when the processor returned normally for every new
  message, so an unreachable Ollama makes the next poll re-fetch the same
  window instead of silently dropping bills. A ``none`` or rejected
  result is a normal return: the message was handled, there is simply
  nothing to store.
* **One short transaction per message, opened only when there is
  something to write.** ``save_fact`` and ``plan`` share the session and
  commit together, so a fact never exists without its reminder having
  been attempted. The pre-filter and the LLM call run outside any
  transaction because the LLM call can take seconds.
* **The body is never persisted or logged** (ADR-009 privacy table).
  Log lines carry the message id, counts and the pre-filter's cue tags
  (which hold at most one amount string), never ``body_text``.
* **``low_priority`` candidates are still extracted.** The pre-filter is
  recall-first; the extractor and validators own precision.

The scheduler (#78) and the Reminders API (#79) read the rows this writes;
they never call this module.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.gmail import GmailMessage
from app.core.database import AsyncSessionLocal
from app.services.bill_prefilter import EmailMessageInput, prefilter
from app.services.fact_extractor import (
    ExtractionInput,
    ExtractionResult,
    FactExtractor,
    save_fact,
)
from app.services.reminder_planner import ReminderPlanner

logger = logging.getLogger(__name__)

#: Anything that yields an ``AsyncSession`` as an async context manager —
#: the app's ``AsyncSessionLocal`` in production, a scoped factory in tests.
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass
class PipelineStats:
    """Process-local counters so ``/gmail/status`` can show work done (cheap)."""

    seen: int = 0  #: messages handed to the processor
    skipped: int = 0  #: pre-filter said "not a candidate"
    extracted: int = 0  #: LLM calls completed (any result kind)
    stored: int = 0  #: facts upserted (reminder planned in the same commit)


class GmailPipelineProcessor:
    """Callable ``MessageProcessor`` wiring #75 → #76 → #77 per message."""

    def __init__(
        self,
        extractor: FactExtractor | None = None,
        planner: ReminderPlanner | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        """Wire the pipeline; every dependency is injectable for tests.

        Args:
            extractor: Bill extractor; defaults to the Ollama-backed one.
            planner: Reminder planner; defaults to app settings + real clock.
            session_factory: Session source; defaults to the app's factory.
        """
        self.extractor = extractor or FactExtractor()
        self.planner = planner or ReminderPlanner()
        self._sessions: SessionFactory = session_factory or AsyncSessionLocal
        self.stats = PipelineStats()

    @staticmethod
    def to_prefilter_input(message: GmailMessage) -> EmailMessageInput:
        """Map a ``GmailMessage`` onto what the pre-filter (#75) expects."""
        return EmailMessageInput(
            sender=message.sender,
            subject=message.subject,
            body=message.body_text,
            label_ids=list(message.label_ids),
        )

    @staticmethod
    def to_extraction_input(message: GmailMessage) -> ExtractionInput:
        """Map a ``GmailMessage`` onto what the extractor (#76) expects."""
        return ExtractionInput(
            message_id=message.id,
            thread_id=message.thread_id,
            sender=message.sender,
            subject=message.subject,
            received_at=message.received_at,
            body=message.body_text,
        )

    async def __call__(self, message: GmailMessage) -> None:
        """Process one message; raises only on extractor transport errors."""
        self.stats.seen += 1
        gate = prefilter(self.to_prefilter_input(message))
        if not gate.is_candidate:
            self.stats.skipped += 1
            logger.debug("gmail pipeline: %s not a bill candidate", message.id)
            return
        logger.debug(
            "gmail pipeline: %s candidate (low_priority=%s, cues=%s)",
            message.id,
            gate.low_priority,
            gate.matched_cues,
        )
        extraction_input = self.to_extraction_input(message)
        # Propagates on LLM transport errors: that is the cursor-veto contract.
        result = await self.extractor.extract(extraction_input)
        self.stats.extracted += 1
        if result.kind != "bill" or result.rejected:
            logger.info("gmail pipeline: %s extracted no fact", message.id)
            return
        await self._store(extraction_input, result)

    async def _store(
        self, extraction_input: ExtractionInput, result: ExtractionResult
    ) -> None:
        """Upsert the fact and plan its reminder in one transaction.

        For a re-delivered message whose reminder the user has confirmed or
        edited (#145) both calls are deliberate no-ops: ``save_fact`` returns
        the frozen fact's id and ``plan`` returns the reminder unchanged.
        """
        async with self._sessions() as session:
            fact_id = await save_fact(
                session, extraction_input, result, self.extractor.version
            )
            if fact_id is None:  # defensive: save_fact declined (no confidence)
                return
            reminder = await self.planner.plan(session, fact_id)
            await session.commit()
        self.stats.stored += 1
        logger.info(
            "gmail pipeline: %s stored fact %s, reminder %s",
            extraction_input.message_id,
            fact_id,
            getattr(reminder, "state", None),
        )
