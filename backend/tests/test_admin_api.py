"""Integration tests for the system/admin API (#161).

``/admin/*`` exists so the app can be tested and operated without clicking
through the UI: inspect what is indexed, clear one kind of data, or reset
everything. Those are exactly the actions that must not be reachable by
accident, so the contract pinned here is mostly about *who can call it*:

* off by default: every admin route answers 404, as if it did not exist;
* enabled with a too-short token: still 404 (a misconfigured install must
  not expose a guessable door);
* enabled, wrong or missing ``X-Admin-Token``: 401, nothing else leaks;
* enabled, right header: the route works.

Data tests use real rows in the test Postgres (``require_db``) so cascades
(messages with conversations, reminders with facts) are exercised, not
assumed. Header values are built at runtime so nothing here resembles a
credential to a secret scanner.
"""

import re
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.core.config import settings
from app.models.answer_trace import AnswerTraceRecord
from app.models.chunk import ChunkRecord
from app.models.conversation import ConversationRecord, MessageRecord
from app.models.email_fact import EmailFactRecord
from app.models.gmail_sync_state import GmailSyncStateRecord
from app.models.reminder import ReminderRecord
from app.models.source import SourceRecord

UTC = timezone.utc
HEADER = "X-Admin-Token"
# Runtime-built, zero-entropy stand-ins for the configured system token.
GOOD = "g" * 32
WRONG = "w" * 32
TOO_SHORT = "s" * 8

# (method, path) for every admin operation; the access tests walk this list
# so a new route cannot be added without inheriting the gate.
ADMIN_ROUTES: list[tuple[str, str]] = [
    ("GET", "/admin/stats"),
    ("GET", "/admin/config"),
    ("GET", "/admin/files"),
    ("GET", "/admin/chunks"),
    ("DELETE", "/admin/conversations"),
    ("DELETE", "/admin/index"),
    ("DELETE", "/admin/reminders"),
    ("POST", "/admin/reset"),
    ("GET", "/admin/traces"),
    ("GET", "/admin/traces/00000000-0000-4000-8000-000000000184"),
    ("GET", "/admin/conversations"),
    ("GET", "/admin/conversations/00000000-0000-4000-8000-000000000185"),
]


# ---------------------------------------------------------------------------
# Fixtures and seed helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def client(require_db) -> Iterator[TestClient]:
    """Plain app client; each test decides whether the admin API is on."""
    from app.main import app

    yield TestClient(app)


@pytest.fixture
def admin_on(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Enable the admin API with a valid token; return the auth headers."""
    monkeypatch.setattr(settings, "admin_api_enabled", True)
    monkeypatch.setattr(settings, "admin_api_token", GOOD)
    return {HEADER: GOOD}


async def _wipe_everything() -> None:
    """Empty every table the admin API can touch."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        for model in (
            AnswerTraceRecord,
            ConversationRecord,
            ChunkRecord,
            SourceRecord,
            EmailFactRecord,
            GmailSyncStateRecord,
        ):
            await session.execute(delete(model))


@pytest.fixture(autouse=True)
async def _clean(require_db) -> AsyncIterator[None]:
    """Start and finish every test with empty tables."""
    from app.core.database import init_db

    await init_db()
    await _wipe_everything()
    yield
    await _wipe_everything()


def _chunk(file_path: str, namespace: str, index: int, text: str) -> ChunkRecord:
    """One indexed chunk with a zero vector (content is what tests read)."""
    return ChunkRecord(
        file_path=file_path,
        page_number=1,
        chunk_index=index,
        source_type="local",
        namespace=namespace,
        file_hash="0" * 64,
        indexed_at=datetime(2026, 12, 1, tzinfo=UTC),
        content=text,
        embedding=[0.0] * 768,
    )


def _trace(
    conversation_id: Any,
    message_id: Any,
    created_at: datetime = datetime(2026, 12, 2, tzinfo=UTC),
    question: str = "Where?",
) -> AnswerTraceRecord:
    """One answer trace; linked to a chat's answer or (both ``None``) not."""
    return AnswerTraceRecord(
        id=uuid4(),
        created_at=created_at,
        conversation_id=conversation_id,
        message_id=message_id,
        question=question,
        mode="medium",
        top_k=10,
        streamed=True,
        outcome="answered",
        answer_tier="raw",
        refused=False,
        wiki_refused=True,
        tiers=[{"tier": "raw", "passages": 1, "result": "answered"}],
        passages=[
            {
                "tier": "raw",
                "namespace": "raw",
                "file_path": "notes/a.md",
                "page_number": 1,
                "chunk_index": 0,
                "score": 0.7,
                "rank": 1,
                "cited": True,
            }
        ],
        config={"hybrid_search": True},
        embed_ms=10.0,
        retrieve_ms=5.0,
        generate_ms=100.0,
        first_token_ms=40.0,
        total_ms=115.0,
    )


async def seed_all() -> None:
    """One of everything: 2 chats, 3 raw + 2 wiki chunks, a source, a bill.

    Plus two answer traces: one linked to the second chat's answer, one not.
    """
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        for title in ("First chat", "Second chat"):
            chat = ConversationRecord(title=title)
            chat.messages = [
                MessageRecord(role="user", content="q"),
                MessageRecord(role="assistant", content="a"),
            ]
            session.add(chat)
        await session.flush()
        session.add(_trace(chat.id, chat.messages[1].id))
        session.add(_trace(None, None))
        session.add(SourceRecord(type="local_folder", label="Notes", folder_path="/n"))
        session.add_all(
            [
                _chunk("notes/a.md", "raw", 0, "alpha one"),
                _chunk("notes/a.md", "raw", 1, "alpha two"),
                _chunk("notes/b.md", "raw", 0, "beta"),
                _chunk("wiki/notes/a.md", "wiki", 0, "wiki alpha"),
                _chunk("wiki/index.md", "wiki", 0, "wiki index"),
            ]
        )
        fact = EmailFactRecord(
            source_message_id=f"msg-admin-{uuid4()}",
            source_thread_id="thr-admin",
            sender="billing@example.com.au",
            subject="Your bill",
            received_at=datetime(2026, 12, 1, tzinfo=UTC),
            kind="bill",
            evidence="Total due $10.00",
            confidence="high",
            extractor_version="test/bill-0",
        )
        session.add(fact)
        await session.flush()
        session.add(
            ReminderRecord(
                fact_id=fact.id,
                dedupe_key=f"admin:{uuid4()}",
                title="Bill",
                due_date=datetime(2026, 12, 18, tzinfo=UTC).date(),
                remind_at=datetime(2026, 12, 16, 22, 0, tzinfo=UTC),
                state="scheduled",
            )
        )


async def count(model: Any, **where: Any) -> int:
    """Row count for ``model``, optionally filtered by column equality."""
    from app.core.database import AsyncSessionLocal

    stmt = select(func.count()).select_from(model)
    for column, value in where.items():
        stmt = stmt.where(getattr(model, column) == value)
    async with AsyncSessionLocal() as session:
        return int((await session.execute(stmt)).scalar_one())


# ---------------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_admin_routes_do_not_exist_by_default(
    client: TestClient, method: str, path: str
) -> None:
    """Shipped default: 404 on every admin route, with or without a header."""
    assert settings.admin_api_enabled is False
    assert client.request(method, path).status_code == 404
    assert client.request(method, path, headers={HEADER: GOOD}).status_code == 404


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_short_token_keeps_admin_api_hidden(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    """Enabling with a weak token must not open the door, even to that token."""
    monkeypatch.setattr(settings, "admin_api_enabled", True)
    monkeypatch.setattr(settings, "admin_api_token", TOO_SHORT)

    response = client.request(method, path, headers={HEADER: TOO_SHORT})

    assert response.status_code == 404


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_enabled_admin_routes_require_the_right_header(
    client: TestClient, admin_on: dict[str, str], method: str, path: str
) -> None:
    """No header and a wrong header are both 401 and reveal nothing."""
    missing = client.request(method, path)
    wrong = client.request(method, path, headers={HEADER: WRONG})

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert missing.json() == wrong.json() == {"detail": "Invalid admin token"}
    assert GOOD not in missing.text + wrong.text


async def test_wrong_token_changes_nothing(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """A rejected destructive call must not have run."""
    await seed_all()

    assert client.post("/admin/reset", headers={HEADER: WRONG}).status_code == 401

    assert await count(ConversationRecord) == 2
    assert await count(ChunkRecord) == 5


# ---------------------------------------------------------------------------
# Read routes
# ---------------------------------------------------------------------------


async def test_stats_counts_everything(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """One call answers 'what is in this install right now?'."""
    await seed_all()

    body = client.get("/admin/stats", headers=admin_on).json()

    assert body["conversations"] == 2
    assert body["messages"] == 4
    assert body["sources"] == 1
    assert body["chunks"] == {"raw": 3, "wiki": 2}
    assert body["files"] == {"raw": 2, "wiki": 2}
    assert body["email_facts"] == 1
    assert body["reminders"] == 1
    assert body["traces"] == 2
    assert set(body["jobs"]) == {"ingest", "wiki", "watcher"}


def test_config_redacts_credentials(
    client: TestClient, admin_on: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Effective settings are visible; anything credential-like is masked."""
    oauth_value = "o" * 20
    monkeypatch.setattr(settings, "google_drive_client_secret", oauth_value)

    response = client.get("/admin/config", headers=admin_on)
    body = response.json()

    assert response.status_code == 200
    assert body["llm_model"] == settings.llm_model
    assert body["chunk_size"] == settings.chunk_size
    assert body["admin_api_token"] == "***"
    assert body["google_drive_client_secret"] == "***"
    assert GOOD not in response.text
    assert oauth_value not in response.text
    # The DSN keeps host and database (useful) but never the password.
    assert "copilot:copilot@" not in body["postgres_dsn"]
    assert "***@" in body["postgres_dsn"]


async def test_files_lists_indexed_files_per_namespace(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """Which files are searchable, and how many chunks each has."""
    await seed_all()

    everything = client.get("/admin/files", headers=admin_on).json()["files"]
    wiki_only = client.get(
        "/admin/files", params={"namespace": "wiki"}, headers=admin_on
    ).json()["files"]

    assert {"file_path": "notes/a.md", "namespace": "raw", "chunks": 2} in everything
    assert len(everything) == 4
    assert [item["file_path"] for item in wiki_only] == [
        "wiki/index.md",
        "wiki/notes/a.md",
    ]


async def test_chunks_returns_text_in_order_without_vectors(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """Read back exactly what was indexed for one file (or one wiki page)."""
    await seed_all()

    response = client.get(
        "/admin/chunks", params={"file_path": "notes/a.md"}, headers=admin_on
    )
    chunks = response.json()["chunks"]

    assert [c["content"] for c in chunks] == ["alpha one", "alpha two"]
    assert [c["chunk_index"] for c in chunks] == [0, 1]
    assert "embedding" not in response.text


async def test_chunks_limit_is_bounded(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """``limit`` caps the page and rejects absurd values."""
    await seed_all()

    two = client.get("/admin/chunks", params={"limit": 2}, headers=admin_on)
    huge = client.get("/admin/chunks", params={"limit": 100000}, headers=admin_on)

    assert len(two.json()["chunks"]) == 2
    assert huge.status_code == 422


# ---------------------------------------------------------------------------
# Destructive routes: each removes its own scope and nothing else
# ---------------------------------------------------------------------------


async def test_clear_conversations_only(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """Clearing chat history leaves the knowledge base and reminders alone."""
    await seed_all()

    body = client.delete("/admin/conversations", headers=admin_on).json()

    assert body == {"conversations": 2, "messages": 4, "traces": 2}
    assert await count(ConversationRecord) == 0
    assert await count(AnswerTraceRecord) == 0
    assert await count(MessageRecord) == 0
    assert await count(ChunkRecord) == 5
    assert await count(ReminderRecord) == 1


@pytest.mark.parametrize(
    ("namespace", "removed", "raw_left", "wiki_left", "sources_left"),
    [("wiki", 2, 3, 0, 1), ("raw", 3, 0, 2, 1), ("all", 5, 0, 0, 0)],
)
async def test_clear_index_by_namespace(
    client: TestClient,
    admin_on: dict[str, str],
    namespace: str,
    removed: int,
    raw_left: int,
    wiki_left: int,
    sources_left: int,
) -> None:
    """``wiki`` and ``raw`` clear chunks only; ``all`` also forgets sources."""
    await seed_all()

    response = client.delete(
        "/admin/index", params={"namespace": namespace}, headers=admin_on
    )

    assert response.json()["chunks"] == removed
    assert await count(ChunkRecord, namespace="raw") == raw_left
    assert await count(ChunkRecord, namespace="wiki") == wiki_left
    assert await count(SourceRecord) == sources_left
    assert await count(ConversationRecord) == 2


def test_clear_index_requires_a_known_namespace(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """No default: deleting the index must be spelled out."""
    assert client.delete("/admin/index", headers=admin_on).status_code == 422
    assert (
        client.delete(
            "/admin/index", params={"namespace": "nope"}, headers=admin_on
        ).status_code
        == 422
    )


async def test_clear_reminders_only(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """Facts go, reminders cascade with them, documents and chats stay."""
    await seed_all()

    body = client.delete("/admin/reminders", headers=admin_on).json()

    assert body == {"email_facts": 1, "reminders": 1}
    assert await count(EmailFactRecord) == 0
    assert await count(ReminderRecord) == 0
    assert await count(ChunkRecord) == 5
    assert await count(ConversationRecord) == 2
    assert await count(AnswerTraceRecord) == 2


async def test_reset_clears_everything_and_reports_counts(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """One call returns the install to empty and says what it removed."""
    await seed_all()

    response = client.post("/admin/reset", headers=admin_on)

    assert response.status_code == 200
    assert response.json() == {
        "conversations": 2,
        "messages": 4,
        "chunks": 5,
        "sources": 1,
        "email_facts": 1,
        "reminders": 1,
        "traces": 2,
    }
    for model in (
        ConversationRecord,
        ChunkRecord,
        SourceRecord,
        EmailFactRecord,
        AnswerTraceRecord,
    ):
        assert await count(model) == 0


async def test_app_is_usable_straight_after_reset(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """No restart needed: the schema survives, so normal routes keep working."""
    await seed_all()
    client.post("/admin/reset", headers=admin_on)

    created = client.post("/conversations", json={"title": "After reset"})
    listed = client.get("/conversations").json()
    stats = client.get("/admin/stats", headers=admin_on).json()

    assert created.status_code in (200, 201)
    assert len(listed["conversations"] if isinstance(listed, dict) else listed) == 1
    assert stats["conversations"] == 1
    assert stats["chunks"] == {"raw": 0, "wiki": 0}


async def test_reset_refuses_while_a_job_is_running(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    """Deleting under a running ingest would leave half-written data behind."""
    from app.api import ingest

    await seed_all()
    ingest._ingest_status.update(state="running")
    try:
        response = client.post("/admin/reset", headers=admin_on)
    finally:
        ingest._ingest_status.update(state="idle")

    assert response.status_code == 409
    assert "ingest" in response.json()["detail"]
    assert await count(ChunkRecord) == 5


# ---------------------------------------------------------------------------
# Answer traces (#184): read-only, newest first
# ---------------------------------------------------------------------------


async def _seed_traces() -> tuple[ConversationRecord, list[AnswerTraceRecord]]:
    """Three traces: two in one chat (one older), one unlinked."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        chat = ConversationRecord(title="Traced chat")
        chat.messages = [MessageRecord(role="assistant", content="a")]
        session.add(chat)
        await session.flush()
        traces = [
            _trace(chat.id, None, datetime(2026, 12, 1, tzinfo=UTC), "Oldest?"),
            _trace(None, None, datetime(2026, 12, 2, tzinfo=UTC), "Unlinked?"),
            _trace(
                chat.id,
                chat.messages[0].id,
                datetime(2026, 12, 3, tzinfo=UTC),
                "Newest?",
            ),
        ]
        session.add_all(traces)
    return chat, traces


async def test_traces_are_listed_newest_first_as_summaries(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    await _seed_traces()

    body = client.get("/admin/traces", headers=admin_on).json()

    assert [t["question"] for t in body["traces"]] == [
        "Newest?",
        "Unlinked?",
        "Oldest?",
    ]
    newest = body["traces"][0]
    assert newest["outcome"] == "answered"
    assert newest["answer_tier"] == "raw"
    assert newest["total_ms"] == 115.0
    assert (newest["passages"], newest["cited"]) == (1, 1)
    assert "tiers" not in newest  # detail lives at /admin/traces/{id}


async def test_traces_filter_by_conversation_and_limit(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    chat, _ = await _seed_traces()

    in_chat = client.get(
        "/admin/traces", params={"conversation_id": str(chat.id)}, headers=admin_on
    ).json()["traces"]
    limited = client.get("/admin/traces", params={"limit": 1}, headers=admin_on).json()[
        "traces"
    ]

    assert [t["question"] for t in in_chat] == ["Newest?", "Oldest?"]
    assert {t["conversation_id"] for t in in_chat} == {str(chat.id)}
    assert [t["question"] for t in limited] == ["Newest?"]


def test_trace_list_limit_is_bounded(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    for bad in (0, 501):
        response = client.get("/admin/traces", params={"limit": bad}, headers=admin_on)
        assert response.status_code == 422


async def test_one_trace_returns_the_full_record(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    chat, traces = await _seed_traces()
    newest = traces[2]

    body = client.get(f"/admin/traces/{newest.id}", headers=admin_on).json()

    assert body["id"] == str(newest.id)
    assert body["conversation_id"] == str(chat.id)
    assert body["message_id"] == str(chat.messages[0].id)
    # Rows stored before #171 have no rounds; they read back as an empty list.
    assert body["tiers"] == [
        {"tier": "raw", "passages": 1, "result": "answered", "rounds": []}
    ]
    assert body["passages"][0]["file_path"] == "notes/a.md"
    assert body["passages"][0]["round"] == 1
    assert body["timings"] == {
        "hyde_ms": None,
        "embed_ms": 10.0,
        "retrieve_ms": 5.0,
        "generate_ms": 100.0,
        "first_token_ms": 40.0,
        "total_ms": 115.0,
    }
    assert body["wiki_refused"] is True


def test_unknown_trace_is_404(client: TestClient, admin_on: dict[str, str]) -> None:
    response = client.get(f"/admin/traces/{uuid4()}", headers=admin_on)

    assert response.status_code == 404
    assert response.json() == {"detail": "Trace not found"}


# ---------------------------------------------------------------------------
# Clear routes refuse while a conflicting job is writing (#230)
# ---------------------------------------------------------------------------


@pytest.fixture
def job_running(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Mark one background job as running; everything returns to idle after.

    ``ingest`` and ``wiki`` use their status stores, ``source sync`` a live
    per-source progress store, ``Gmail sync`` the manual-sync task.
    """
    from app.api import gmail, ingest, sources, wiki
    from app.core.jobs import StatusStore

    def start(job: str) -> None:
        if job == "ingest":
            ingest._ingest_status.update(state="running")
        elif job == "wiki":
            wiki._wiki_status.update(state="running")
        elif job == "source sync":
            sources._source_progress["src-230"] = StatusStore({"state": "running"})
        elif job == "Gmail sync":
            monkeypatch.setattr(gmail._manual_task, "is_running", lambda: True)
        else:
            raise AssertionError(f"unknown job {job}")

    yield start
    ingest._ingest_status.update(state="idle")
    wiki._wiki_status.update(state="idle")
    sources._source_progress.pop("src-230", None)


@pytest.mark.parametrize("job", ["ingest", "wiki", "source sync"])
@pytest.mark.parametrize("namespace", ["raw", "wiki", "all"])
async def test_clear_index_refuses_while_the_index_is_written(
    client: TestClient,
    admin_on: dict[str, str],
    job_running: Callable[[str], None],
    namespace: str,
    job: str,
) -> None:
    """Ingest, wiki compile and source sync all write chunks (sync also sources)."""
    await seed_all()
    job_running(job)

    response = client.delete(
        "/admin/index", params={"namespace": namespace}, headers=admin_on
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": f"Cannot clear the index while a job is running: {job}"
    }
    assert await count(ChunkRecord) == 5
    assert await count(SourceRecord) == 1


async def test_clear_reminders_refuses_while_gmail_syncs(
    client: TestClient,
    admin_on: dict[str, str],
    job_running: Callable[[str], None],
) -> None:
    """A Gmail sync writes facts, reminders and its cursor."""
    await seed_all()
    job_running("Gmail sync")

    response = client.delete("/admin/reminders", headers=admin_on)

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Cannot clear reminders while a job is running: Gmail sync"
    }
    assert await count(EmailFactRecord) == 1
    assert await count(ReminderRecord) == 1


async def test_reset_also_refuses_while_gmail_syncs(
    client: TestClient,
    admin_on: dict[str, str],
    job_running: Callable[[str], None],
) -> None:
    """Reset clears the reminder tables too, so a Gmail sync conflicts."""
    await seed_all()
    job_running("Gmail sync")

    response = client.post("/admin/reset", headers=admin_on)

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Cannot reset while a job is running: Gmail sync"
    }
    assert await count(ConversationRecord) == 2


@pytest.mark.parametrize(
    ("method", "path", "job"),
    [
        # No background job writes chats, messages or traces.
        ("DELETE", "/admin/conversations", "ingest"),
        ("DELETE", "/admin/conversations", "wiki"),
        ("DELETE", "/admin/conversations", "source sync"),
        ("DELETE", "/admin/conversations", "Gmail sync"),
        # Document jobs never touch bill facts or reminders.
        ("DELETE", "/admin/reminders", "ingest"),
        ("DELETE", "/admin/reminders", "wiki"),
        ("DELETE", "/admin/reminders", "source sync"),
        # A Gmail sync never writes chunks or sources.
        ("DELETE", "/admin/index?namespace=all", "Gmail sync"),
    ],
)
async def test_clear_runs_under_jobs_that_do_not_conflict(
    client: TestClient,
    admin_on: dict[str, str],
    job_running: Callable[[str], None],
    method: str,
    path: str,
    job: str,
) -> None:
    await seed_all()
    job_running(job)

    response = client.request(method, path, headers=admin_on)

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Conversations (#185): the owner reads every chat with its citations
# ---------------------------------------------------------------------------

#: A stored citation, as ``messages.sources`` holds it.
_CITATION = {
    "file_path": "notes/a.md",
    "namespace": "raw",
    "page_number": 1,
    "chunk_index": 0,
    "score": 0.81,
    "passages": 2,
}


async def _seed_chats() -> tuple[ConversationRecord, ConversationRecord, Any]:
    """Two chats: an older empty one and a newer one with a traced answer."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        old = ConversationRecord(
            title="Old chat", updated_at=datetime(2026, 12, 1, tzinfo=UTC)
        )
        new = ConversationRecord(
            title="New chat", updated_at=datetime(2026, 12, 3, tzinfo=UTC)
        )
        new.messages = [
            MessageRecord(
                role="user",
                content="Where is alpha?",
                created_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
            ),
            MessageRecord(
                role="assistant",
                content="In notes/a.md.",
                sources=[_CITATION],
                created_at=datetime(2026, 12, 3, 9, 1, tzinfo=UTC),
            ),
        ]
        session.add_all([old, new])
        await session.flush()
        trace = _trace(new.id, new.messages[1].id)
        session.add(trace)
    return old, new, trace.id


async def test_conversations_are_listed_newest_first_with_counts(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    old, new, _ = await _seed_chats()

    body = client.get("/admin/conversations", headers=admin_on).json()

    assert body["total"] == 2
    assert [c["title"] for c in body["conversations"]] == ["New chat", "Old chat"]
    newest, oldest = body["conversations"]
    assert newest["id"] == str(new.id)
    assert newest["message_count"] == 2
    assert newest["last_message_at"].startswith("2026-12-03T09:01")
    assert (oldest["message_count"], oldest["last_message_at"]) == (0, None)


async def test_conversation_list_pages_with_limit_and_offset(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    await _seed_chats()

    first = client.get(
        "/admin/conversations", params={"limit": 1}, headers=admin_on
    ).json()
    second = client.get(
        "/admin/conversations", params={"limit": 1, "offset": 1}, headers=admin_on
    ).json()

    assert [c["title"] for c in first["conversations"]] == ["New chat"]
    assert [c["title"] for c in second["conversations"]] == ["Old chat"]
    assert first["total"] == second["total"] == 2


def test_conversation_list_limit_is_bounded(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    for params in ({"limit": 0}, {"limit": 501}, {"offset": -1}):
        response = client.get("/admin/conversations", params=params, headers=admin_on)
        assert response.status_code == 422


async def test_one_conversation_shows_turns_citations_and_trace_links(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    _, new, trace_id = await _seed_chats()

    body = client.get(f"/admin/conversations/{new.id}", headers=admin_on).json()

    assert (body["id"], body["title"]) == (str(new.id), "New chat")
    user, answer = body["messages"]
    assert (user["role"], user["content"], user["trace_id"]) == (
        "user",
        "Where is alpha?",
        None,
    )
    assert user["sources"] == []
    assert answer["role"] == "assistant"
    assert answer["trace_id"] == str(trace_id)
    assert answer["sources"][0]["file_path"] == "notes/a.md"
    assert answer["sources"][0]["score"] == 0.81


def test_unknown_conversation_is_404(
    client: TestClient, admin_on: dict[str, str]
) -> None:
    response = client.get(f"/admin/conversations/{uuid4()}", headers=admin_on)

    assert response.status_code == 404
    assert response.json() == {"detail": "Conversation not found"}


# ---------------------------------------------------------------------------
# OpenAPI: the admin API is discoverable and clearly marked
# ---------------------------------------------------------------------------


def _operations(schema: dict) -> list[tuple[str, str, dict]]:
    """Flatten an OpenAPI document into (method, path, operation) rows."""
    return [
        (method, path, operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
    ]


def test_every_operation_has_a_tag_and_a_description(client: TestClient) -> None:
    """Swagger groups every route and explains it; nothing is left 'default'."""
    operations = _operations(client.get("/openapi.json").json())

    assert operations
    for method, path, operation in operations:
        assert operation.get("tags"), f"{method.upper()} {path} has no tag"
        assert operation.get("description"), f"{method.upper()} {path} undocumented"


def test_only_admin_operations_require_the_token_scheme(client: TestClient) -> None:
    """The Authorize button applies to /admin/* and to nothing else."""
    schema = client.get("/openapi.json").json()
    schemes = schema["components"]["securitySchemes"]

    assert schemes["AdminToken"] == {
        "type": "apiKey",
        "in": "header",
        "name": HEADER,
        "description": schemes["AdminToken"]["description"],
    }
    for method, path, operation in _operations(schema):
        secured = bool(operation.get("security"))
        assert secured == path.startswith("/admin"), f"{method.upper()} {path}"
        if secured:
            assert operation["tags"] == ["admin"]


#: The one frontend module allowed to name the admin routes (#185).
ADMIN_MODULE = "api/admin.ts"
#: Block and line comments; ``(?<!:)`` keeps ``http://`` inside strings.
_TS_COMMENTS = re.compile(r"/\*.*?\*/|(?<!:)//[^\n]*", re.S)
#: A string or template literal containing an ``/admin`` route. Imports of
#: the admin module (``"../api/admin"``) are not route references.
_ADMIN_ROUTE = re.compile(r"[\"'`][^\"'`\n]*(?<!/api)/admin\b")


def _references_admin_route(source: str) -> bool:
    """Whether TypeScript source names an ``/admin`` route outside comments."""
    return bool(_ADMIN_ROUTE.search(_TS_COMMENTS.sub("", source)))


def test_admin_route_detector() -> None:
    """The guard below sees route literals, not imports or comments."""
    assert _references_admin_route('fetch("/admin/stats")')
    assert _references_admin_route("request(`/admin${path}`)")
    assert _references_admin_route("const u = `${BASE}/admin/reset`;")
    assert not _references_admin_route('import { adminApi } from "../api/admin";')
    assert not _references_admin_route("// calls /admin/stats\n/** `/admin/*` */")


def test_only_the_admin_module_calls_the_admin_api() -> None:
    """Only ``src/api/admin.ts`` may name an ``/admin`` route (#185).

    The owner's admin page reaches the system API through that one module,
    so "what in the UI can reset the install?" is one file to read. Tests
    may name the routes (to assert they are *not* called); shipped code
    elsewhere may not. Before #185 no frontend file could reference it.
    """
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    shipped = {
        path.relative_to(src).as_posix()
        for path in src.rglob("*.ts*")
        if ".test." not in path.name
        and _references_admin_route(path.read_text(encoding="utf-8"))
    }

    assert shipped == {ADMIN_MODULE}
