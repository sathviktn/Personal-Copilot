"""Answer traces in Postgres: write, link, prune, erase (#184).

The recorder (``tests/test_answer_trace.py``) builds a trace in memory;
this file pins what happens to it afterwards, against the real test
database:

* :class:`~app.services.trace_store.TraceWriter` stores it off the answer's
  path, and a failed write is logged and swallowed;
* appending the assistant message with its ``trace_id`` links the trace to
  the message and the conversation, so deleting the chat deletes the trace;
* :func:`~app.services.trace_store.prune_traces` keeps only the last
  ``TRACE_RETENTION_DAYS`` days, tested with a fixed clock (``0`` keeps
  nothing);
* ``POST /query`` and ``POST /query/stream`` each store exactly one trace.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from sqlalchemy import delete, func, select

from app.core.config import settings
from app.models.answer_trace import AnswerTraceRecord
from app.models.conversation import ConversationRecord
from app.models.schemas import AnswerTrace, TraceTimings
from app.services import trace_store
from app.services.trace_store import TracePruner, TraceWriter, prune_traces

# monkeypatch targets: the production wiring builds these (#255).
RETRIEVAL_TARGET = "app.services.rag_service.RetrievalService"
CHAT_MODEL_TARGET = "app.services.chat_provider.ChatOllama"


UTC = timezone.utc
NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


def _trace(created_at: datetime = NOW, **overrides: Any) -> AnswerTrace:
    """A finished trace as the recorder would build it."""
    fields: dict[str, Any] = {
        "id": uuid4(),
        "created_at": created_at,
        "question": "Where do I live?",
        "mode": "fast",
        "top_k": 5,
        "streamed": False,
        "outcome": "answered",
        "answer_tier": "raw",
        "refused": False,
        "wiki_refused": True,
        "error": None,
        "tiers": [
            {"tier": "wiki", "passages": 1, "result": "refused"},
            {"tier": "raw", "passages": 1, "result": "answered"},
        ],
        "passages": [
            {
                "tier": "raw",
                "namespace": "raw",
                "file_path": "notes/home.md",
                "page_number": 1,
                "chunk_index": 2,
                "score": 0.8,
                "rank": 1,
                "cited": True,
            }
        ],
        "timings": TraceTimings(
            embed_ms=20, retrieve_ms=10, generate_ms=200, total_ms=230
        ),
        "config": {"hybrid_search": True, "hyde": False},
    }
    fields.update(overrides)
    return AnswerTrace(**fields)


async def _wipe() -> None:
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        await session.execute(delete(AnswerTraceRecord))
        await session.execute(delete(ConversationRecord))


@pytest.fixture(autouse=True)
async def _clean(require_db) -> AsyncIterator[None]:
    await _wipe()
    yield
    await _wipe()


async def _rows() -> list[AnswerTraceRecord]:
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(AnswerTraceRecord).order_by(AnswerTraceRecord.created_at)
        )
        return list(result.scalars().all())


async def _count() -> int:
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        stmt = select(func.count()).select_from(AnswerTraceRecord)
        return int((await session.execute(stmt)).scalar_one())


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


async def test_writer_stores_the_trace_off_the_answer_path() -> None:
    writer = TraceWriter()
    trace = _trace()

    writer.submit(trace)  # returns at once; the INSERT runs as a task
    await writer.drain()

    (row,) = await _rows()
    assert row.id == trace.id
    assert (row.outcome, row.answer_tier, row.wiki_refused) == (
        "answered",
        "raw",
        True,
    )
    assert (row.embed_ms, row.total_ms, row.first_token_ms) == (20, 230, None)
    assert row.passages[0]["file_path"] == "notes/home.md"
    assert (row.conversation_id, row.message_id) == (None, None)


def test_trace_table_has_no_column_for_passage_text() -> None:
    """References, not copies: a deleted file cannot live on in a trace."""
    columns = set(AnswerTraceRecord.__table__.columns.keys())
    assert not columns & {"content", "text", "passage_text", "context"}


async def test_failed_write_is_logged_and_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken_factory() -> Any:
        raise ConnectionError("postgres is down")

    writer = TraceWriter(session_factory=broken_factory)
    with caplog.at_level(logging.WARNING):
        writer.submit(_trace())
        await writer.drain()

    assert "Answer trace" in caplog.text
    assert await _count() == 0


async def test_failed_write_logs_the_error_type_not_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No traceback and no exception text (#258).

    A database error can carry the statement's bound parameters, which
    include the question; the log names the trace and the error type only.
    """

    def broken_factory() -> Any:
        raise ValueError("Where do I live? (bound parameter)")

    writer = TraceWriter(session_factory=broken_factory)
    with caplog.at_level(logging.WARNING):
        writer.submit(_trace())
        await writer.drain()

    (record,) = [r for r in caplog.records if r.name == trace_store.logger.name]
    assert record.exc_info is None
    assert "ValueError" in record.getMessage()
    assert "Where do I live?" not in caplog.text


async def test_a_nul_byte_in_the_question_loses_the_trace() -> None:
    """Measured for #258: Postgres text cannot hold U+0000, so the INSERT
    fails and the trace is dropped (the answer itself was already sent).
    This is why every API and MCP input refuses NUL at the boundary."""
    writer = TraceWriter()
    writer.submit(_trace(question="Where do I\x00 live?"))
    await writer.drain()

    assert await _count() == 0


async def test_trace_written_during_an_admin_clear_survives_unlinked() -> None:
    """The admin clear racing an in-flight trace write (#258).

    The clear runs its DELETEs in one transaction; the trace INSERT runs in
    its own and sets no foreign key (the trace is linked to its message
    later). Forced interleaving: the clear has deleted but not committed
    when the write commits. Neither blocks nor fails; the new trace is not
    in the clear's snapshot, so it survives, unlinked, and is removed by the
    next clear or by retention pruning. docs/security.md records this.
    """
    from app.core.database import AsyncSessionLocal
    from app.services import admin_data

    writer = TraceWriter()
    writer.submit(_trace())  # an earlier answer's trace, already stored
    await writer.drain()
    during = _trace()

    async with AsyncSessionLocal() as session, session.begin():
        removed = await admin_data._clear_conversations(session)
        writer.submit(during)
        await asyncio.wait_for(writer.drain(), timeout=10)  # not blocked

    assert removed["traces"] == 1
    (row,) = await _rows()
    assert row.id == during.id
    assert (row.conversation_id, row.message_id) == (None, None)

    await admin_data.clear_conversations()
    assert await _count() == 0


async def test_wait_for_an_unknown_trace_returns_at_once() -> None:
    await TraceWriter().wait_for(uuid4())


def test_trace_sink_follows_the_retention_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``TRACE_RETENTION_DAYS=0`` switches tracing off."""
    monkeypatch.setattr(settings, "trace_retention_days", 0)
    assert trace_store.trace_sink() is None
    monkeypatch.setattr(settings, "trace_retention_days", 30)
    assert trace_store.trace_sink() is trace_store.trace_writer


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


async def _seed_ages(*days_old: float) -> None:
    writer = TraceWriter()
    for age in days_old:
        writer.submit(_trace(created_at=NOW - timedelta(days=age)))
    await writer.drain()


async def test_prune_keeps_only_the_retention_window() -> None:
    from app.core.database import AsyncSessionLocal

    await _seed_ages(0, 29.9, 30.1, 400)

    async with AsyncSessionLocal() as session, session.begin():
        removed = await prune_traces(session, NOW, retention_days=30)

    assert removed == 2
    assert [row.created_at for row in await _rows()] == [
        NOW - timedelta(days=29.9),
        NOW,
    ]


async def test_retention_zero_keeps_nothing() -> None:
    from app.core.database import AsyncSessionLocal

    await _seed_ages(0, 1)

    async with AsyncSessionLocal() as session, session.begin():
        assert await prune_traces(session, NOW, retention_days=0) == 2


async def test_prune_rejects_a_naive_clock() -> None:
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        with pytest.raises(ValueError, match="timezone-aware"):
            await prune_traces(session, NOW.replace(tzinfo=None), retention_days=30)


async def test_pruner_runs_at_startup_then_on_its_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """First pass before the first sleep; the setting is read on every tick."""
    from app.core.database import AsyncSessionLocal

    await _seed_ages(1, 10)
    monkeypatch.setattr(settings, "trace_retention_days", 5)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    pruner = TracePruner(
        AsyncSessionLocal, interval_seconds=3600, clock=lambda: NOW, sleep=fake_sleep
    )
    with pytest.raises(asyncio.CancelledError):
        await pruner.run_forever()

    assert sleeps == [3600, 3600]
    assert await _count() == 1


async def test_pruner_survives_a_failing_tick(caplog: pytest.LogCaptureFixture):
    def broken_factory() -> Any:
        raise ConnectionError("postgres is down")

    async def stop(seconds: float) -> None:
        raise asyncio.CancelledError

    pruner = TracePruner(broken_factory, interval_seconds=60, sleep=stop)
    with pytest.raises(asyncio.CancelledError):
        await pruner.run_forever()

    assert "Answer trace pruning failed" in caplog.text


# ---------------------------------------------------------------------------
# HTTP: one trace per question, linked to its saved message
# ---------------------------------------------------------------------------


class _FakeRetrieval:
    async def retrieve(self, question, top_k=5, namespace=None, file_paths=None):
        del question, top_k, file_paths
        if namespace != "raw":
            return []
        return [
            Document(
                page_content="Robin lives in Wellington.",
                metadata={"file_path": "notes/sat.md", "namespace": "raw"},
            )
        ]


class _Reply:
    content = "Robin lives in Wellington."


class _FakeModel:
    def __init__(self, **kwargs: Any) -> None:
        del kwargs

    async def ainvoke(self, messages: Any) -> _Reply:
        return _Reply()

    async def astream(self, messages: Any) -> AsyncIterator[_Reply]:
        yield _Reply()


@pytest.fixture
def tracing_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tracing on, with fake retrieval and model behind the real routes."""
    monkeypatch.setattr(settings, "trace_retention_days", 30)
    monkeypatch.setattr(RETRIEVAL_TARGET, _FakeRetrieval)
    monkeypatch.setattr(CHAT_MODEL_TARGET, _FakeModel)


def _app_client() -> TestClient:
    """Used with ``with``: one loop for the writer task, drained at shutdown."""
    from app.main import app

    return TestClient(app)


def _done_payload(body: str) -> dict[str, Any]:
    import json

    last = body.strip().split("\n\n")[-1]
    return json.loads(last.split("data: ", 1)[1])


@pytest.mark.parametrize("streamed", [False, True])
async def test_each_question_stores_one_trace(tracing_on: None, streamed: bool) -> None:
    body = {"question": "Where does Robin live?", "mode": "fast"}
    with _app_client() as client:
        if streamed:
            payload = _done_payload(client.post("/query/stream", json=body).text)
        else:
            payload = client.post("/query", json=body).json()

    (row,) = await _rows()
    assert str(row.id) == payload["trace_id"]
    assert (row.question, row.mode, row.streamed) == (
        "Where does Robin live?",
        "fast",
        streamed,
    )
    assert (row.outcome, row.answer_tier) == ("answered", "raw")


async def test_saving_the_answer_links_its_trace_and_deleting_the_chat_erases_it(
    tracing_on: None,
) -> None:
    with _app_client() as client:
        payload = client.post("/query", json={"question": "Where?"}).json()
        chat = client.post("/conversations", json={"title": "t"}).json()
        message = client.post(
            f"/conversations/{chat['id']}/messages",
            json={
                "role": "assistant",
                "content": payload["answer"],
                "trace_id": payload["trace_id"],
            },
        )
        assert message.status_code == 201

        (row,) = await _rows()
        assert row.conversation_id == UUID(chat["id"])
        assert row.message_id == UUID(message.json()["id"])

        assert client.delete(f"/conversations/{chat['id']}").status_code == 204
    assert await _count() == 0


async def test_an_unknown_trace_id_does_not_block_saving_a_message(
    tracing_on: None,
) -> None:
    with _app_client() as client:
        chat = client.post("/conversations", json={"title": "t"}).json()
        response = client.post(
            f"/conversations/{chat['id']}/messages",
            json={"role": "assistant", "content": "a", "trace_id": str(uuid4())},
        )

    assert response.status_code == 201


# ---------------------------------------------------------------------------
# Scrub of model-written round text stored before #254
# ---------------------------------------------------------------------------

OLD_ROUNDS = [
    {
        "round": 1,
        "verdict": "insufficient",
        "missing": "the key is with Dana at number 16",
        "search_query": "spare key neighbour",
        "added_passages": 1,
        "check_ms": 800.0,
    },
    {"round": 2, "verdict": "sufficient", "missing": None, "check_ms": 5.0},
]


async def _seed_old_rounds() -> None:
    """One trace as #171 stored it: rounds carrying model-written text."""
    from app.core.database import AsyncSessionLocal
    from app.services.trace_store import trace_record

    record = trace_record(_trace())
    record.tiers = [
        {"tier": "raw", "passages": 2, "result": "answered", "rounds": OLD_ROUNDS}
    ]
    async with AsyncSessionLocal() as session, session.begin():
        session.add(record)


async def test_scrub_strips_round_text_from_stored_traces() -> None:
    """``missing`` goes; ``search_query`` becomes its length and hash (#254)."""
    from app.core.database import AsyncSessionLocal
    from app.services.answer_trace import query_fingerprint
    from app.services.trace_store import scrub_round_text

    await _seed_old_rounds()
    writer = TraceWriter()
    writer.submit(_trace(created_at=NOW - timedelta(hours=1)))  # nothing to scrub
    await writer.drain()

    async with AsyncSessionLocal() as session, session.begin():
        assert await scrub_round_text(session) == 1
    async with AsyncSessionLocal() as session, session.begin():
        assert await scrub_round_text(session) == 0  # idempotent

    old = next(row for row in await _rows() if row.tiers[0].get("rounds"))
    first, second = old.tiers[0]["rounds"]
    chars, digest = query_fingerprint("spare key neighbour")
    assert first == {
        "round": 1,
        "verdict": "insufficient",
        "search_query_chars": chars,
        "search_query_hash": digest,
        "added_passages": 1,
        "check_ms": 800.0,
    }
    assert "missing" not in second and "search_query" not in second
    assert "Dana" not in str(old.tiers)


async def test_pruner_tick_also_scrubs_round_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The startup pass cleans old rows; no migration needed (JSONB)."""
    from app.core.database import AsyncSessionLocal

    monkeypatch.setattr(settings, "trace_retention_days", 30)
    await _seed_old_rounds()

    await TracePruner(AsyncSessionLocal, interval_seconds=1, clock=lambda: NOW).tick()

    (row,) = await _rows()
    assert "missing" not in str(row.tiers) and "spare key" not in str(row.tiers)
