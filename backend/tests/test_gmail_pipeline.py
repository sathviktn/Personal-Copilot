"""Tests for the Gmail pipeline processor (#132, design doc §2–§5).

The processor is the ``MessageProcessor`` the sync (#73) calls per message,
chaining pre-filter (#75) → extractor (#76) → ``save_fact`` → planner (#77).
Three layers:

* **Routing without a database** — a spy ``FactLLM`` proves non-candidates
  never reach the model, ``low_priority`` candidates still do, a model
  transport error propagates (the cursor-veto contract) and a ``none``
  answer is swallowed without touching the database. A session factory
  that *fails if called* stands in for Postgres in those cases.
* **Logging hygiene** — ``caplog`` at DEBUG never contains the body text
  (ADR-009 privacy table), on every path.
* **End to end** (``require_db``) — one golden fixture through the whole
  chain with a canned ``BillFact`` answer lands an ``email_facts`` row and
  a ``reminders`` row whose ``remind_at`` is 09:00 Melbourne the day
  before the due date, stored in UTC.
"""

import json
import logging
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, select

from app.connectors.gmail import GmailMessage
from app.models.email_fact import EmailFactRecord
from app.models.reminder import ReminderRecord
from app.services.fact_extractor import FactExtractor
from app.services.gmail_pipeline import GmailPipelineProcessor
from app.services.reminder_planner import ReminderPlanner

UTC = timezone.utc
FIXTURES = Path(__file__).parent / "eval" / "fixtures" / "emails"
PREFIX = "msg-pipe-"
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)

MARKER = "BODY-MARKER-NEVER-LOGGED"
BILL_BODY = f"Total amount due: $184.20\nDue date: 18 December 2026\n{MARKER}"
NEWSLETTER_BODY = f"Five tips for a calmer inbox this week.\n{MARKER}"


def _message(
    message_id: str = "m1",
    *,
    subject: str = "Your bill is ready",
    body: str = BILL_BODY,
    labels: tuple[str, ...] = ("INBOX",),
) -> GmailMessage:
    return GmailMessage(
        id=message_id,
        thread_id=f"t-{message_id}",
        history_id="500",
        sender="billing@southbankenergy.example.com.au",
        subject=subject,
        received_at=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
        label_ids=labels,
        body_text=body,
    )


class SpyLLM:
    """Stub ``FactLLM``: returns ``raw`` (or raises ``error``) and counts calls."""

    def __init__(self, raw: str = '{"kind": "none"}', error: Exception | None = None):
        self.raw = raw
        self.error = error
        self.calls: list[str] = []

    async def generate(self, system: str, user: str) -> str:
        self.calls.append(user)
        if self.error is not None:
            raise self.error
        return self.raw


def _no_db(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the database must not be touched on this path")


def _processor(llm: SpyLLM, session_factory: Any = _no_db) -> GmailPipelineProcessor:
    return GmailPipelineProcessor(
        extractor=FactExtractor(llm=llm),
        planner=ReminderPlanner(clock=lambda: NOW),
        session_factory=session_factory,
    )


# ---------------------------------------------------------------------------
# Routing: pre-filter gate, veto contract, none result
# ---------------------------------------------------------------------------


async def test_non_candidate_never_reaches_the_extractor() -> None:
    llm = SpyLLM(error=AssertionError("LLM called for a non-candidate"))
    processor = _processor(llm)

    await processor(_message(subject="Weekly digest", body=NEWSLETTER_BODY))

    assert llm.calls == []
    assert processor.stats.seen == 1
    assert processor.stats.skipped == 1
    assert processor.stats.extracted == 0


async def test_low_priority_candidate_is_still_extracted() -> None:
    llm = SpyLLM()
    processor = _processor(llm)

    await processor(_message(labels=("INBOX", "CATEGORY_PROMOTIONS")))

    assert len(llm.calls) == 1
    assert processor.stats.extracted == 1


async def test_llm_transport_error_propagates_to_veto_cursor() -> None:
    llm = SpyLLM(error=ConnectionError("Ollama unreachable"))
    processor = _processor(llm)

    with pytest.raises(ConnectionError):
        await processor(_message())


async def test_none_result_does_not_raise_and_touches_no_database() -> None:
    processor = _processor(SpyLLM('{"kind": "none"}'))

    await processor(_message())

    assert processor.stats.extracted == 1
    assert processor.stats.stored == 0


async def test_rejected_result_does_not_raise_and_touches_no_database() -> None:
    hallucinated = {
        "kind": "bill",
        "payee": "Southbank Energy",
        "amount": "999.99",
        "currency": "AUD",
        "due_date": "2026-12-18",
        "is_autopay": False,
        "is_paid_receipt": False,
        "evidence": "Total amount due: $999.99",  # not in the body → rejected
        "model_confidence": 0.95,
    }
    processor = _processor(SpyLLM(json.dumps(hallucinated)))

    await processor(_message())

    assert processor.stats.stored == 0


def test_extraction_input_and_prefilter_input_map_fields_verbatim() -> None:
    message = _message("abc", labels=("INBOX", "CATEGORY_PROMOTIONS"))

    pre = GmailPipelineProcessor.to_prefilter_input(message)
    ext = GmailPipelineProcessor.to_extraction_input(message)

    assert (pre.sender, pre.subject, pre.body) == (
        message.sender,
        message.subject,
        message.body_text,
    )
    assert pre.label_ids == ["INBOX", "CATEGORY_PROMOTIONS"]
    assert ext.message_id == "abc"
    assert ext.thread_id == "t-abc"
    assert (ext.sender, ext.subject, ext.received_at, ext.body) == (
        message.sender,
        message.subject,
        message.received_at,
        message.body_text,
    )


# ---------------------------------------------------------------------------
# Logging hygiene: never the body (ADR-009)
# ---------------------------------------------------------------------------


def _assert_body_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert MARKER not in str(record.args)


async def test_skip_and_none_paths_never_log_body(caplog) -> None:
    with caplog.at_level(logging.DEBUG):
        processor = _processor(SpyLLM())
        await processor(_message("skip", subject="Digest", body=NEWSLETTER_BODY))
        await processor(_message("none"))
    _assert_body_not_logged(caplog)
    assert any("skip" in r.getMessage() for r in caplog.records)


async def test_error_path_never_logs_body(caplog) -> None:
    with caplog.at_level(logging.DEBUG):
        processor = _processor(SpyLLM(error=ConnectionError(f"down {MARKER}")))
        with pytest.raises(ConnectionError):
            await processor(_message("err"))
    _assert_body_not_logged(caplog)


# ---------------------------------------------------------------------------
# End to end with Postgres: golden fixture → email_facts → reminders
# ---------------------------------------------------------------------------


def _fixture(fixture_id: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{fixture_id}.json").read_text())


def _canned_answer(fixture: dict[str, Any]) -> str:
    """The model's JSON for a fixture: its ``expected`` block minus eval-only keys."""
    exp = fixture["expected"]
    bill = {k: v for k, v in exp.items() if k not in ("confidence", "dedupe_group")}
    return json.dumps({**bill, "model_confidence": 0.95})


def _fixture_message(fixture: dict[str, Any]) -> GmailMessage:
    return GmailMessage(
        id=PREFIX + fixture["id"],
        thread_id="thr-" + fixture["id"],
        history_id="700",
        sender=fixture["from"],
        subject=fixture["subject"],
        received_at=datetime.fromisoformat(fixture["received_at"]),
        label_ids=("INBOX",),
        body_text=fixture["body_text"],
    )


@pytest.fixture
async def clean_facts(require_db):
    from app.core.database import AsyncSessionLocal

    async def _clean() -> None:
        async with AsyncSessionLocal() as s, s.begin():
            await s.execute(
                delete(EmailFactRecord).where(
                    EmailFactRecord.source_message_id.like(PREFIX + "%")
                )
            )

    await _clean()
    yield AsyncSessionLocal
    await _clean()


async def test_golden_bill_end_to_end_creates_fact_and_reminder(
    clean_facts, caplog
) -> None:
    fixture = _fixture("au-electricity-bill")
    llm = SpyLLM(_canned_answer(fixture))
    processor = GmailPipelineProcessor(
        extractor=FactExtractor(llm=llm),
        planner=ReminderPlanner(clock=lambda: NOW),
        session_factory=clean_facts,
    )

    with caplog.at_level(logging.DEBUG):
        await processor(_fixture_message(fixture))

    async with clean_facts() as session:
        fact = (
            await session.execute(
                select(EmailFactRecord).where(
                    EmailFactRecord.source_message_id == PREFIX + fixture["id"]
                )
            )
        ).scalar_one()
        reminder = (
            await session.execute(
                select(ReminderRecord).where(ReminderRecord.fact_id == fact.id)
            )
        ).scalar_one()

    assert fact.payee == "Southbank Energy"
    assert fact.amount == Decimal("184.20")
    assert fact.confidence == "high"
    assert fact.extractor_version == processor.extractor.version
    # Due 18 Dec 2026, lead 1 day, 09:00 Australia/Melbourne (AEDT, UTC+11).
    assert reminder.remind_at == datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
    assert reminder.state == "scheduled"
    assert processor.stats.stored == 1
    for record in caplog.records:
        assert "Harbourline" not in record.getMessage()


async def test_reprocessing_same_message_is_idempotent(clean_facts) -> None:
    fixture = _fixture("au-electricity-bill")
    llm = SpyLLM(_canned_answer(fixture))
    processor = GmailPipelineProcessor(
        extractor=FactExtractor(llm=llm),
        planner=ReminderPlanner(clock=lambda: NOW),
        session_factory=clean_facts,
    )

    await processor(_fixture_message(fixture))
    await processor(_fixture_message(fixture))

    async with clean_facts() as session:
        facts = list(
            (
                await session.execute(
                    select(EmailFactRecord).where(
                        EmailFactRecord.source_message_id == PREFIX + fixture["id"]
                    )
                )
            ).scalars()
        )
        reminders = list(
            (
                await session.execute(
                    select(ReminderRecord).where(ReminderRecord.fact_id == facts[0].id)
                )
            ).scalars()
        )
    assert len(facts) == 1
    assert len(reminders) == 1


# ---------------------------------------------------------------------------
# Wiring: the real sync service uses the pipeline, not CountingProcessor
# ---------------------------------------------------------------------------


async def test_get_sync_service_wires_the_pipeline_processor(monkeypatch) -> None:
    import app.api.gmail as gmail_api

    monkeypatch.setattr(gmail_api, "_sync_service", None)
    monkeypatch.setattr(gmail_api, "_sync_http_client", None)
    try:
        service = gmail_api._get_sync_service()
        assert isinstance(service._processor, GmailPipelineProcessor)
    finally:
        await gmail_api.stop_sync_loop()  # closes the client it opened
