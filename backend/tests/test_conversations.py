"""Integration tests for conversation persistence.

Chats must survive a page refresh: conversations and their messages are
stored in Postgres and served over ``/conversations`` endpoints. All
tests are gated on a real test database via ``require_db``.
"""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(require_db) -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest.fixture(autouse=True)
async def _clean_conversations(require_db) -> None:
    """Start every test from an empty conversations table."""
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal, init_db
    from app.models.conversation import ConversationRecord, MessageRecord

    await init_db()
    async with AsyncSessionLocal() as session:
        await session.execute(delete(MessageRecord))
        await session.execute(delete(ConversationRecord))
        await session.commit()


def test_create_conversation_returns_id_and_default_title(
    client: TestClient,
) -> None:
    """POST /conversations creates a chat with a default title."""
    resp = client.post("/conversations", json={})

    assert resp.status_code == 201
    body = resp.json()
    assert body["id"]
    assert body["title"] == "New chat"


def test_append_and_fetch_messages_in_order(client: TestClient) -> None:
    """Messages persist with role, content, and sources, in insert order."""
    conversation_id = client.post("/conversations", json={}).json()["id"]

    first = client.post(
        f"/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "What is Robin building?"},
    )
    second = client.post(
        f"/conversations/{conversation_id}/messages",
        json={
            "role": "assistant",
            "content": "Robin is building Personal Copilot.",
            "sources": [
                {"file_path": "about-me/bio.md", "namespace": "raw", "score": 0.9}
            ],
        },
    )

    assert first.status_code == 201
    assert second.status_code == 201

    detail = client.get(f"/conversations/{conversation_id}")
    assert detail.status_code == 200
    messages = detail.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "What is Robin building?"
    assert messages[1]["sources"][0]["file_path"] == "about-me/bio.md"


def test_first_user_message_sets_conversation_title(client: TestClient) -> None:
    """The first user message becomes the title of an untitled chat."""
    conversation_id = client.post("/conversations", json={}).json()["id"]

    client.post(
        f"/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "What is Robin's current project?"},
    )

    detail = client.get(f"/conversations/{conversation_id}")
    assert detail.json()["title"] == "What is Robin's current project?"


def test_long_first_message_title_is_truncated(client: TestClient) -> None:
    """Auto-titles stay short enough for a sidebar list."""
    conversation_id = client.post("/conversations", json={}).json()["id"]

    client.post(
        f"/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "x" * 500},
    )

    title = client.get(f"/conversations/{conversation_id}").json()["title"]
    assert len(title) <= 60


def test_list_conversations_most_recent_first(client: TestClient) -> None:
    """GET /conversations orders by last activity, newest first."""
    first_id = client.post("/conversations", json={"title": "first"}).json()["id"]
    second_id = client.post("/conversations", json={"title": "second"}).json()["id"]

    # Touch the older conversation so it becomes the most recent.
    client.post(
        f"/conversations/{first_id}/messages",
        json={"role": "user", "content": "bump"},
    )

    listing = client.get("/conversations").json()["conversations"]
    assert [c["id"] for c in listing] == [first_id, second_id]
    assert listing[0]["message_count"] == 1


def test_delete_conversation_removes_messages(client: TestClient) -> None:
    """DELETE removes the conversation and cascades to its messages."""
    conversation_id = client.post("/conversations", json={}).json()["id"]
    client.post(
        f"/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "hello"},
    )

    delete_resp = client.delete(f"/conversations/{conversation_id}")
    assert delete_resp.status_code == 204

    assert client.get(f"/conversations/{conversation_id}").status_code == 404


def test_message_endpoints_404_on_missing_conversation(
    client: TestClient,
) -> None:
    """Appending to or reading an unknown conversation id is a 404."""
    missing = "00000000-0000-0000-0000-000000000000"

    read = client.get(f"/conversations/{missing}")
    append = client.post(
        f"/conversations/{missing}/messages",
        json={"role": "user", "content": "hi"},
    )

    assert read.status_code == 404
    assert append.status_code == 404


def test_message_rejects_invalid_role(client: TestClient) -> None:
    """Only user/assistant roles are storable."""
    conversation_id = client.post("/conversations", json={}).json()["id"]

    resp = client.post(
        f"/conversations/{conversation_id}/messages",
        json={"role": "system", "content": "injected"},
    )

    assert resp.status_code == 422
