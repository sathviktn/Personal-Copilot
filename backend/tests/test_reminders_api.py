"""Integration tests for the Reminders API (#79, design doc §6).

``GET /reminders`` lists reminders joined with the email fact that
grounds them; ``PATCH /reminders/{id}`` drives the user-owned half of the
state machine with a discriminated-union body on ``action``.

Every test uses real rows in the test Postgres (``require_db``) so the
CHECK constraint, the ``uq_reminders_dedupe_key`` UNIQUE and the
``fact`` join are exercised rather than mocked. The planner's clock is
injected through the ``get_planner`` dependency, so whether a confirmed
reminder lands in ``scheduled`` or ``due`` never depends on the real date.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.models.email_fact import EmailFactRecord
from app.models.reminder import ReminderRecord
from app.services.reminder_planner import ReminderPlanner, dedupe_key

UTC = timezone.utc
# 14:00 AEDT on 3 Dec 2026 — "today" in Melbourne is 2026-12-03.
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
PREFIX = "msg-api79-"


# ---------------------------------------------------------------------------
# Fixtures and seed helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def client(require_db, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """App client with Gmail on, whose planner reports the fixed ``NOW``."""
    from app.api import reminders
    from app.core.config import settings
    from app.main import app

    # Reminders only exist through Gmail; the routes 404 while it is off.
    monkeypatch.setattr(settings, "gmail_enabled", True)

    app.dependency_overrides[reminders.get_planner] = lambda: ReminderPlanner(
        clock=lambda: NOW
    )
    yield TestClient(app)
    app.dependency_overrides.pop(reminders.get_planner, None)


async def _wipe_reminder_tables() -> None:
    """Remove every fact (reminders cascade) so list assertions are exact."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        await session.execute(delete(EmailFactRecord))


@pytest.fixture(autouse=True)
async def _clean(require_db) -> AsyncIterator[None]:
    """Start and finish every test with empty ``email_facts``/``reminders``."""
    from app.core.database import init_db

    await init_db()
    await _wipe_reminder_tables()
    yield
    await _wipe_reminder_tables()


def make_fact(**overrides: Any) -> EmailFactRecord:
    """A high-confidence AUD bill fact; override any column."""
    fields: dict[str, Any] = {
        "source_message_id": PREFIX + str(uuid4()),
        "source_thread_id": "thr-api79",
        "sender": "billing@southbank.example.com.au",
        "subject": "Your December bill",
        "received_at": NOW - timedelta(days=2),
        "kind": "bill",
        "payee": "Southbank Energy",
        "amount": Decimal("184.20"),
        "currency": "AUD",
        "due_date": date(2026, 12, 18),
        "is_autopay": False,
        "is_paid_receipt": False,
        "evidence": "Total amount due: $184.20 by 18 December 2026",
        "confidence": "high",
        "model_confidence": 0.92,
        "extractor_version": "test/bill-00000000",
    }
    fields.update(overrides)
    return EmailFactRecord(**fields)


async def seed(state: str, fact: dict[str, Any] | None = None, **reminder: Any) -> UUID:
    """Store one fact + one reminder in ``state``; return the reminder id."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        record = make_fact(**(fact or {}))
        session.add(record)
        await session.flush()
        fields: dict[str, Any] = {
            "fact_id": record.id,
            "dedupe_key": f"api79:{uuid4()}",
            "title": "Southbank Energy: AUD 184.20 due 18 Dec 2026",
            "due_date": record.due_date or date(2026, 12, 1),
            "remind_at": datetime(2026, 12, 16, 22, 0, tzinfo=UTC),
            "state": state,
        }
        fields.update(reminder)
        row = ReminderRecord(**fields)
        session.add(row)
        await session.commit()
        return row.id


async def load(reminder_id: UUID) -> tuple[ReminderRecord, EmailFactRecord]:
    """Re-read a reminder and its fact straight from the database."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        reminder = await session.get(ReminderRecord, reminder_id)
        assert reminder is not None
        fact = await session.get(EmailFactRecord, reminder.fact_id)
        assert fact is not None
        return reminder, fact


def patch(client: TestClient, reminder_id: UUID, body: dict[str, Any]) -> Any:
    """``PATCH /reminders/{id}`` shorthand."""
    return client.patch(f"/reminders/{reminder_id}", json=body)


# ---------------------------------------------------------------------------
# GET /reminders
# ---------------------------------------------------------------------------


async def test_list_returns_reminder_joined_with_its_fact(client: TestClient) -> None:
    rid = await seed("scheduled", fact={"is_autopay": True})

    resp = client.get("/reminders")

    assert resp.status_code == 200
    [item] = resp.json()["reminders"]
    assert item["id"] == str(rid)
    assert item["state"] == "scheduled"
    assert item["title"] == "Southbank Energy: AUD 184.20 due 18 Dec 2026"
    assert item["due_date"] == "2026-12-18"
    assert item["remind_at"].startswith("2026-12-16T22:00:00")
    assert item["snooze_until"] is None
    assert item["overdue"] is False
    assert item["is_autopay"] is True
    assert item["payee"] == "Southbank Energy"
    assert item["amount"] == "184.20"  # string: exact money, never a float
    assert item["currency"] == "AUD"
    assert item["confidence"] == "high"
    assert item["evidence"] == "Total amount due: $184.20 by 18 December 2026"
    assert item["sender"] == "billing@southbank.example.com.au"
    assert item["subject"] == "Your December bill"
    assert item["received_at"].startswith("2026-12-01T03:00:00")
    assert item["gmail_message_id"].startswith(PREFIX)
    assert item["gmail_thread_id"] == "thr-api79"
    assert item["fact_id"]
    assert item["created_at"] and item["updated_at"]


async def test_list_orders_by_remind_at(client: TestClient) -> None:
    late = await seed("scheduled", remind_at=datetime(2026, 12, 20, tzinfo=UTC))
    early = await seed("due", remind_at=datetime(2026, 12, 1, tzinfo=UTC))
    mid = await seed("needs_review", remind_at=datetime(2026, 12, 10, tzinfo=UTC))

    ids = [r["id"] for r in client.get("/reminders").json()["reminders"]]

    assert ids == [str(early), str(mid), str(late)]


async def test_list_default_excludes_only_dismissed(client: TestClient) -> None:
    kept = {
        state: await seed(state)
        for state in ("needs_review", "scheduled", "due", "done", "snoozed")
    }
    await seed("dismissed")

    states = {r["state"] for r in client.get("/reminders").json()["reminders"]}

    assert states == set(kept)


async def test_list_filters_by_repeated_state_param(client: TestClient) -> None:
    for state in ("needs_review", "scheduled", "due", "dismissed"):
        await seed(state)

    resp = client.get("/reminders?state=due&state=needs_review")

    assert {r["state"] for r in resp.json()["reminders"]} == {"due", "needs_review"}


async def test_list_filters_by_comma_separated_state(client: TestClient) -> None:
    for state in ("scheduled", "due", "dismissed"):
        await seed(state)

    resp = client.get("/reminders?state=dismissed,scheduled")

    assert {r["state"] for r in resp.json()["reminders"]} == {"dismissed", "scheduled"}


async def test_list_rejects_unknown_state(client: TestClient) -> None:
    resp = client.get("/reminders?state=due,paid")

    assert resp.status_code == 422
    assert "paid" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# PATCH — happy paths
# ---------------------------------------------------------------------------


async def test_confirm_schedules_a_needs_review_reminder(client: TestClient) -> None:
    rid = await seed(
        "needs_review",
        fact={"confidence": "low"},
        remind_at=NOW,  # planner placeholder for unreviewed rows
    )

    resp = patch(client, rid, {"action": "confirm"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "scheduled"
    # 09:00 AEDT (UTC+11) on 17 Dec = 22:00 UTC on 16 Dec.
    assert body["remind_at"].startswith("2026-12-16T22:00:00")
    assert body["overdue"] is False


async def test_confirm_marks_due_when_remind_time_has_passed(
    client: TestClient,
) -> None:
    rid = await seed("needs_review", fact={"due_date": date(2026, 12, 4)})

    body = patch(client, rid, {"action": "confirm"}).json()

    # Remind 09:00 3 Dec local = 22:00 UTC 2 Dec, before NOW → due, not overdue.
    assert body["state"] == "due"
    assert body["overdue"] is False


async def test_confirm_overdue_bill_is_due_and_flagged(client: TestClient) -> None:
    rid = await seed("needs_review", fact={"due_date": date(2026, 11, 30)})

    body = patch(client, rid, {"action": "confirm"}).json()

    assert body["state"] == "due"
    assert body["overdue"] is True


async def test_untouched_reminder_has_no_ownership_stamps(client: TestClient) -> None:
    await seed("scheduled")

    [item] = client.get("/reminders").json()["reminders"]

    assert item["user_confirmed_at"] is None
    assert item["user_edited_at"] is None


async def test_confirm_stamps_reminder_and_fact_as_user_confirmed(
    client: TestClient,
) -> None:
    """#145: the stamp is what later stops re-extraction undoing the confirm."""
    rid = await seed("needs_review", fact={"confidence": "low"})

    body = patch(client, rid, {"action": "confirm"}).json()

    reminder, fact = await load(rid)
    assert body["user_confirmed_at"] == "2026-12-03T03:00:00Z"  # planner clock
    assert body["user_edited_at"] is None
    assert reminder.user_confirmed_at == NOW and reminder.user_edited_at is None
    assert fact.user_confirmed_at == NOW and fact.user_edited_at is None


async def test_edit_stamps_reminder_and_fact_as_user_edited(
    client: TestClient,
) -> None:
    rid = await seed("scheduled")

    body = patch(client, rid, {"action": "edit", "amount": "199.95"}).json()

    reminder, fact = await load(rid)
    assert body["user_edited_at"] == "2026-12-03T03:00:00Z"
    assert body["user_confirmed_at"] is None
    assert reminder.user_edited_at == NOW and reminder.user_confirmed_at is None
    assert fact.user_edited_at == NOW and fact.user_confirmed_at is None


@pytest.mark.parametrize(
    "body",
    [
        {"action": "done"},
        {"action": "dismiss"},
        {"action": "snooze", "snooze_until": "2026-12-05T00:00:00Z"},
    ],
)
async def test_other_actions_leave_ownership_stamps_alone(
    client: TestClient, body: dict[str, Any]
) -> None:
    rid = await seed("scheduled")

    out = patch(client, rid, body).json()

    assert out["user_confirmed_at"] is None
    assert out["user_edited_at"] is None


async def test_edit_recomputes_remind_at_title_and_dedupe_key(
    client: TestClient,
) -> None:
    rid = await seed("scheduled")

    resp = patch(
        client,
        rid,
        {
            "action": "edit",
            "payee": "Southbank Water",
            "amount": "99.5",
            "currency": "aud",
            "due_date": "2027-01-15",
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    # 09:00 AEDT on 14 Jan 2027 = 22:00 UTC on 13 Jan.
    assert body["remind_at"] == "2027-01-13T22:00:00Z"
    assert body["due_date"] == "2027-01-15"
    assert body["payee"] == "Southbank Water"
    assert body["amount"] == "99.50"
    assert body["currency"] == "AUD"
    assert body["state"] == "scheduled"
    assert body["title"] == "Southbank Water: AUD 99.50 due 15 Jan 2027"
    reminder, fact = await load(rid)
    assert reminder.dedupe_key == dedupe_key(
        "Southbank Water", Decimal("99.50"), "AUD", date(2027, 1, 15)
    )
    assert fact.payee == "Southbank Water"
    assert fact.due_date == date(2027, 1, 15)


async def test_edit_remind_at_uses_aest_in_winter(client: TestClient) -> None:
    rid = await seed("scheduled")

    body = patch(client, rid, {"action": "edit", "due_date": "2027-07-10"}).json()

    # 09:00 AEST (UTC+10) on 9 Jul 2027 = 23:00 UTC on 8 Jul.
    assert body["remind_at"] == "2027-07-08T23:00:00Z"


async def test_edit_moves_due_back_to_scheduled_when_date_pushed_out(
    client: TestClient,
) -> None:
    rid = await seed("due", fact={"due_date": date(2026, 12, 3)}, overdue=False)

    body = patch(client, rid, {"action": "edit", "due_date": "2026-12-24"}).json()

    assert body["state"] == "scheduled"
    assert body["overdue"] is False


async def test_edit_into_the_past_makes_scheduled_due_and_overdue(
    client: TestClient,
) -> None:
    rid = await seed("scheduled")

    body = patch(client, rid, {"action": "edit", "due_date": "2026-11-28"}).json()

    assert body["state"] == "due"
    assert body["overdue"] is True


async def test_edit_keeps_needs_review_until_confirmed(client: TestClient) -> None:
    rid = await seed(
        "needs_review",
        fact={"due_date": None, "confidence": "low"},
        dedupe_key="fact:placeholder",
    )

    body = patch(client, rid, {"action": "edit", "due_date": "2026-12-22"}).json()

    assert body["state"] == "needs_review"
    assert body["due_date"] == "2026-12-22"
    assert body["remind_at"] == "2026-12-20T22:00:00Z"


async def test_edit_keeps_snoozed_state(client: TestClient) -> None:
    until = NOW + timedelta(days=1)
    rid = await seed("snoozed", snooze_until=until)

    body = patch(client, rid, {"action": "edit", "amount": "200"}).json()

    assert body["state"] == "snoozed"
    assert body["amount"] == "200.00"


async def test_edit_requires_at_least_one_field(client: TestClient) -> None:
    rid = await seed("scheduled")

    assert patch(client, rid, {"action": "edit"}).status_code == 422


async def test_edit_onto_an_existing_bill_is_409(client: TestClient) -> None:
    await seed(
        "scheduled",
        dedupe_key=dedupe_key(
            "Southbank Water", Decimal("50.00"), "AUD", date(2026, 12, 20)
        ),
    )
    rid = await seed("scheduled")

    resp = patch(
        client,
        rid,
        {
            "action": "edit",
            "payee": "Southbank Water",
            "amount": "50",
            "due_date": "2026-12-20",
        },
    )

    assert resp.status_code == 409
    assert "already" in resp.json()["detail"]


@pytest.mark.parametrize("start", ["needs_review", "scheduled", "due", "snoozed"])
async def test_done_from_open_states(client: TestClient, start: str) -> None:
    rid = await seed(start, snooze_until=NOW + timedelta(hours=2))

    body = patch(client, rid, {"action": "done"}).json()

    assert body["state"] == "done"
    assert body["snooze_until"] is None


@pytest.mark.parametrize("start", ["needs_review", "scheduled", "due", "snoozed"])
async def test_dismiss_from_open_states(client: TestClient, start: str) -> None:
    rid = await seed(start)

    assert patch(client, rid, {"action": "dismiss"}).json()["state"] == "dismissed"


@pytest.mark.parametrize("start", ["scheduled", "due", "snoozed"])
async def test_snooze_sets_snooze_until(client: TestClient, start: str) -> None:
    rid = await seed(start)

    resp = patch(
        client, rid, {"action": "snooze", "snooze_until": "2026-12-05T22:00:00Z"}
    )

    assert resp.status_code == 200
    assert resp.json()["state"] == "snoozed"
    assert resp.json()["snooze_until"] == "2026-12-05T22:00:00Z"


# ---------------------------------------------------------------------------
# PATCH — invalid transitions (409), bad input (422), unknown id (404)
# ---------------------------------------------------------------------------

INVALID = [
    ("confirm", "scheduled"),
    ("confirm", "due"),
    ("confirm", "done"),
    ("confirm", "dismissed"),
    ("confirm", "snoozed"),
    ("edit", "done"),
    ("edit", "dismissed"),
    ("done", "done"),
    ("done", "dismissed"),
    ("dismiss", "done"),
    ("dismiss", "dismissed"),
    ("snooze", "needs_review"),
    ("snooze", "done"),
    ("snooze", "dismissed"),
]

BODIES: dict[str, dict[str, Any]] = {
    "confirm": {"action": "confirm"},
    "edit": {"action": "edit", "amount": "1.00"},
    "done": {"action": "done"},
    "dismiss": {"action": "dismiss"},
    "snooze": {"action": "snooze", "snooze_until": "2026-12-05T22:00:00Z"},
}


@pytest.mark.parametrize(("action", "start"), INVALID)
async def test_invalid_transition_is_409_and_row_unchanged(
    client: TestClient, action: str, start: str
) -> None:
    rid = await seed(start)

    resp = patch(client, rid, BODIES[action])

    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert action in detail and start in detail
    reminder, fact = await load(rid)
    assert reminder.state == start
    assert fact.amount == Decimal("184.20")


async def test_confirm_without_due_date_is_409(client: TestClient) -> None:
    rid = await seed(
        "needs_review",
        fact={"due_date": None, "confidence": "low"},
        dedupe_key="fact:no-date",
    )

    resp = patch(client, rid, {"action": "confirm"})

    assert resp.status_code == 409
    assert "due date" in resp.json()["detail"]


@pytest.mark.parametrize(
    "until", ["2026-12-03T02:59:59Z", "2026-12-03T03:00:00Z", "2020-01-01T00:00:00Z"]
)
async def test_snooze_until_not_in_future_is_422(
    client: TestClient, until: str
) -> None:
    rid = await seed("due")

    resp = patch(client, rid, {"action": "snooze", "snooze_until": until})

    assert resp.status_code == 422
    assert (await load(rid))[0].state == "due"


async def test_snooze_requires_snooze_until(client: TestClient) -> None:
    rid = await seed("due")

    assert patch(client, rid, {"action": "snooze"}).status_code == 422


async def test_snooze_rejects_naive_datetime(client: TestClient) -> None:
    rid = await seed("due")

    resp = patch(client, rid, {"action": "snooze", "snooze_until": "2026-12-05T09:00"})

    assert resp.status_code == 422


async def test_unknown_action_is_422(client: TestClient) -> None:
    rid = await seed("due")

    assert patch(client, rid, {"action": "pay"}).status_code == 422


async def test_unknown_reminder_is_404(client: TestClient) -> None:
    resp = patch(client, uuid4(), {"action": "done"})

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Reminder not found"


async def test_patch_bumps_updated_at(client: TestClient) -> None:
    old = datetime(2026, 1, 1, tzinfo=UTC)
    rid = await seed("due", updated_at=old)

    patch(client, rid, {"action": "done"})

    reminder, _ = await load(rid)
    assert reminder.updated_at > old


async def test_list_sees_patched_state(client: TestClient) -> None:
    rid = await seed("due")
    patch(client, rid, {"action": "dismiss"})

    assert client.get("/reminders").json()["reminders"] == []
    dismissed = client.get("/reminders?state=dismissed").json()["reminders"]
    assert [r["id"] for r in dismissed] == [str(rid)]


async def test_get_planner_dependency_builds_default_planner() -> None:
    from app.api.reminders import get_planner

    assert isinstance(get_planner(), ReminderPlanner)


async def test_seed_helper_rows_are_visible(require_db) -> None:
    """Guard: the seed helper writes where the API reads (same test DB)."""
    from app.core.database import AsyncSessionLocal

    rid = await seed("due")
    async with AsyncSessionLocal() as session:
        found = await session.scalar(
            select(ReminderRecord.id).where(ReminderRecord.id == rid)
        )
    assert found == rid


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/reminders"), ("patch", f"/reminders/{uuid4()}")],
)
def test_reminder_routes_404_while_gmail_is_off(
    require_db, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    """Like ``/gmail/*`` (#256): with Gmail off there are no reminders to
    show, the UI no longer asks, and the routes do not exist."""
    from app.core.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "gmail_enabled", False)
    kwargs: dict[str, Any] = {"json": {"action": "done"}} if method == "patch" else {}

    response = getattr(TestClient(app), method)(path, **kwargs)

    assert response.status_code == 404
    assert "disabled" in response.json()["detail"]  # not "reminder not found"
