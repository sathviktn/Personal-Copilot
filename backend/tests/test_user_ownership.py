"""End-to-end tests: user edits and confirmations survive re-extraction (#145).

The Gmail sync can hand the pipeline a message it has already processed
(the full-sync fallback when the history cursor 404s re-delivers the whole
lookback window). Before #145 that silently undid the user's work:
``save_fact`` overwrote the values they had corrected and the planner sent
a reminder they had confirmed back to ``needs_review``.

Each test drives the *real* chain — ``GmailPipelineProcessor`` (stubbed
``FactLLM``, real Postgres via ``require_db``) and ``PATCH /reminders/{id}``
through the FastAPI app — in the order a user would cause it:

1. process an email, 2. confirm or edit the reminder, 3. process the same
email again (or a duplicate notice for the same bill), 4. assert nothing
the user did has moved.

A control test proves the opposite for rows the user never touched: an
improved extraction must still update them, so the fix can't be "never
overwrite anything".
"""

import json
from collections.abc import AsyncIterator, Iterator
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.connectors.gmail import GmailMessage
from app.models.email_fact import EmailFactRecord
from app.models.reminder import ReminderRecord
from app.services.fact_extractor import FactExtractor
from app.services.gmail_pipeline import GmailPipelineProcessor
from app.services.reminder_planner import ReminderPlanner

UTC = timezone.utc
# 14:00 AEDT on 3 Dec 2026 — "today" in Melbourne is 2026-12-03.
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
PREFIX = "msg-own145-"

# 09:00 AEDT (UTC+11) the day before the due date, stored as UTC.
REMIND_FOR_18_DEC = datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
REMIND_FOR_21_DEC = datetime(2026, 12, 19, 22, 0, tzinfo=UTC)

BILL_BODY = (
    "Previous balance: $120.00 (paid, thank you)\n"
    "Total amount due: $184.20\n"
    "Due date: 18 December 2026"
)
FINAL_NOTICE_BODY = "Final notice: your bill of $184.20 is due on 18 December 2026."
EXTENSION_BODY = (
    "Your payment extension is approved: $184.20 is now due on 21 December 2026."
)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def client(require_db, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """App client with Gmail on, whose planner reports the fixed ``NOW``."""
    from app.api import reminders
    from app.core.config import settings
    from app.main import app

    # Reminders only exist through Gmail; the routes 404 while it is off (#256).
    monkeypatch.setattr(settings, "gmail_enabled", True)

    app.dependency_overrides[reminders.get_planner] = lambda: ReminderPlanner(
        clock=lambda: NOW
    )
    yield TestClient(app)
    app.dependency_overrides.pop(reminders.get_planner, None)


@pytest.fixture(autouse=True)
async def _clean(require_db) -> AsyncIterator[None]:
    """Remove this module's facts (reminders cascade) before and after."""
    from app.core.database import AsyncSessionLocal, init_db

    async def _wipe() -> None:
        async with AsyncSessionLocal() as session, session.begin():
            await session.execute(
                delete(EmailFactRecord).where(
                    EmailFactRecord.source_message_id.like(PREFIX + "%")
                )
            )

    await init_db()
    await _wipe()
    yield
    await _wipe()


class CannedLLM:
    """Stub ``FactLLM`` that always answers with one fixed JSON document."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.raw = json.dumps(answer)

    async def generate(self, system: str, user: str) -> str:
        """Return the canned answer, ignoring the prompt."""
        return self.raw


def message(message_id: str, body: str = BILL_BODY) -> GmailMessage:
    """A bill-like email that passes the pre-filter."""
    return GmailMessage(
        id=PREFIX + message_id,
        thread_id="thr-" + message_id,
        history_id="900",
        sender="billing@southbankenergy.example.com.au",
        subject="Your bill is ready",
        received_at=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
        label_ids=("INBOX",),
        body_text=body,
    )


def answer(evidence: str, **overrides: Any) -> dict[str, Any]:
    """The model's reading of a bill; ``model_confidence`` < 0.7 stores ``low``."""
    bill: dict[str, Any] = {
        "kind": "bill",
        "payee": "Southbank Energy",
        "amount": "184.20",
        "currency": "AUD",
        "due_date": "2026-12-18",
        "is_autopay": False,
        "is_paid_receipt": False,
        "evidence": evidence,
        "model_confidence": 0.95,
    }
    bill.update(overrides)
    return bill


BILL_EVIDENCE = "Total amount due: $184.20\nDue date: 18 December 2026"


async def process(msg: GmailMessage, model_answer: dict[str, Any]) -> None:
    """Run one message through the real pipeline, as a (re-)sync would."""
    from app.core.database import AsyncSessionLocal

    processor = GmailPipelineProcessor(
        extractor=FactExtractor(llm=CannedLLM(model_answer)),
        planner=ReminderPlanner(clock=lambda: NOW),
        session_factory=AsyncSessionLocal,
    )
    await processor(msg)
    assert processor.stats.stored == 1  # guard: the email was not rejected


async def fact_of(message_id: str) -> EmailFactRecord:
    """The stored fact for one of this module's messages."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        return (
            await session.execute(
                select(EmailFactRecord).where(
                    EmailFactRecord.source_message_id == PREFIX + message_id
                )
            )
        ).scalar_one()


async def all_reminders() -> list[ReminderRecord]:
    """Every reminder created by this module's facts, oldest first."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ReminderRecord)
            .join(EmailFactRecord, ReminderRecord.fact_id == EmailFactRecord.id)
            .where(EmailFactRecord.source_message_id.like(PREFIX + "%"))
            .order_by(ReminderRecord.created_at)
        )
        return list(result.scalars())


async def only_reminder() -> ReminderRecord:
    """The single reminder that should exist; fails if there are 0 or 2+."""
    (reminder,) = await all_reminders()
    return reminder


def patch(client: TestClient, reminder: ReminderRecord, body: dict[str, Any]) -> Any:
    """``PATCH /reminders/{id}``; asserts the user action itself succeeded."""
    resp = client.patch(f"/reminders/{reminder.id}", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Confirmed low-confidence reminder + the same message again
# ---------------------------------------------------------------------------


async def test_confirmed_reminder_stays_scheduled_when_message_is_reprocessed(
    client: TestClient,
) -> None:
    low = answer(BILL_EVIDENCE, model_confidence=0.4)
    await process(message("confirm"), low)
    before = await only_reminder()
    assert before.state == "needs_review"

    confirmed = patch(client, before, {"action": "confirm"})
    assert confirmed["state"] == "scheduled"

    await process(message("confirm"), low)  # full-sync fallback re-delivers it

    after = await only_reminder()
    assert after.id == before.id
    assert after.state == "scheduled"
    assert after.remind_at == REMIND_FOR_18_DEC


# ---------------------------------------------------------------------------
# 2. Edited values + the same message again
# ---------------------------------------------------------------------------


async def test_edited_amount_and_due_date_survive_reprocessing(
    client: TestClient,
) -> None:
    await process(message("edit"), answer(BILL_EVIDENCE))
    before = await only_reminder()
    assert before.state == "scheduled"

    edited = patch(
        client,
        before,
        {"action": "edit", "amount": "199.95", "due_date": "2026-12-21"},
    )

    await process(message("edit"), answer(BILL_EVIDENCE))  # extractor says 184.20

    fact = await fact_of("edit")
    after = await only_reminder()  # also proves no second reminder appeared
    assert fact.amount == Decimal("199.95")
    assert fact.due_date == date(2026, 12, 21)
    assert after.id == before.id
    assert after.state == "scheduled"
    assert after.due_date == date(2026, 12, 21)
    assert after.remind_at == REMIND_FOR_21_DEC
    assert after.title == edited["title"]
    assert "199.95" in after.title


async def test_edited_but_unconfirmed_reminder_keeps_edit_and_still_needs_review(
    client: TestClient,
) -> None:
    low = answer(BILL_EVIDENCE, model_confidence=0.4)
    await process(message("edit-low"), low)
    before = await only_reminder()

    patch(client, before, {"action": "edit", "payee": "Southbank Energy Retail"})
    await process(message("edit-low"), low)

    fact = await fact_of("edit-low")
    after = await only_reminder()
    assert fact.payee == "Southbank Energy Retail"
    assert after.id == before.id
    assert after.state == "needs_review"  # an edit alone is not a confirmation
    assert after.title.startswith("Southbank Energy Retail:")


# ---------------------------------------------------------------------------
# 3. Control: a fact the user never touched is still re-extracted
# ---------------------------------------------------------------------------


async def test_untouched_fact_is_still_corrected_by_re_extraction() -> None:
    wrong = answer("Previous balance: $120.00", amount="120.00", model_confidence=0.4)
    await process(message("control"), wrong)
    stale = await only_reminder()
    assert stale.state == "needs_review"
    assert "120.00" in stale.title

    await process(message("control"), answer(BILL_EVIDENCE))  # improved prompt

    fact = await fact_of("control")
    fresh = await only_reminder()
    assert fact.amount == Decimal("184.20")
    assert fact.confidence == "high"
    assert fact.evidence == BILL_EVIDENCE
    assert "184.20" in fresh.title
    assert fresh.state == "scheduled"


# ---------------------------------------------------------------------------
# 4. A different email about the same bill
# ---------------------------------------------------------------------------


async def test_duplicate_notice_does_not_reopen_a_confirmed_reminder(
    client: TestClient,
) -> None:
    await process(message("bill"), answer(BILL_EVIDENCE, model_confidence=0.4))
    before = await only_reminder()
    patch(client, before, {"action": "confirm"})

    await process(
        message("final-notice", FINAL_NOTICE_BODY),
        answer(FINAL_NOTICE_BODY, model_confidence=0.4),
    )

    after = await only_reminder()  # the notice dedupes onto the same row
    assert after.id == before.id
    assert after.state == "scheduled"
    assert after.remind_at == REMIND_FOR_18_DEC


async def test_duplicate_notice_does_not_reset_an_edited_reminder(
    client: TestClient,
) -> None:
    await process(message("bill2"), answer(BILL_EVIDENCE))
    before = await only_reminder()
    edited = patch(client, before, {"action": "edit", "due_date": "2026-12-21"})
    assert edited["state"] == "scheduled"

    # A second email that carries exactly the values the user entered, but
    # which the extractor is unsure about: it lands on the same dedupe key.
    await process(
        message("extension", EXTENSION_BODY),
        answer(EXTENSION_BODY, due_date="2026-12-21", model_confidence=0.4),
    )

    after = await only_reminder()
    assert after.id == before.id
    assert after.state == "scheduled"
    assert after.due_date == date(2026, 12, 21)
    assert after.remind_at == REMIND_FOR_21_DEC
    assert after.title == edited["title"]
