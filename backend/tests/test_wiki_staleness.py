"""``/wiki/status`` says when the wiki is older than the raw documents (#52).

With ``WIKI_AUTO_COMPILE_ENABLED=false`` (the default since #7), wiki-first
routing can answer from a wiki compiled before the latest ingest. These
tests pin the staleness signal, which is derived from the chunks table so
it survives a restart: ``max(indexed_at)`` of ``raw`` vs ``wiki`` rows.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


async def _seed(*rows: tuple[str, datetime]) -> None:
    """Replace all chunks with one row per ``(namespace, indexed_at)``."""
    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord
    from tests.conftest import reset_chunks_table

    await reset_chunks_table()
    async with AsyncSessionLocal() as session:
        async with session.begin():
            for i, (namespace, indexed_at) in enumerate(rows):
                session.add(
                    ChunkRecord(
                        id=uuid4(),
                        # Every compile writes the corpus index; a wiki
                        # without one lost a page since (#175).
                        file_path="wiki/index.md"
                        if namespace == "wiki"
                        else f"{namespace}/{i}.md",
                        chunk_index=0,
                        namespace=namespace,
                        indexed_at=indexed_at,
                        content="x",
                        embedding=[0.0] * 768,
                    )
                )


@pytest.fixture
def client(require_db) -> TestClient:
    """App client against the migrated test database."""
    from app.main import app

    return TestClient(app)


@pytest.fixture(autouse=True)
async def _clean(require_db):
    """Leave the shared chunks table empty for other tests."""
    from tests.conftest import reset_chunks_table

    yield
    await reset_chunks_table()


async def test_stale_when_raw_changed_after_last_compile(client) -> None:
    """A raw chunk newer than every wiki chunk means the wiki is behind."""
    await _seed(("wiki", T0), ("raw", T0 + timedelta(minutes=5)))

    body = client.get("/wiki/status").json()

    assert body["stale"] is True
    assert datetime.fromisoformat(body["raw_updated_at"]) == T0 + timedelta(minutes=5)
    assert datetime.fromisoformat(body["wiki_updated_at"]) == T0


async def test_fresh_when_wiki_compiled_after_raw(client) -> None:
    """Compiling after the last ingest clears the stale flag."""
    await _seed(("raw", T0), ("wiki", T0 + timedelta(minutes=1)))

    assert client.get("/wiki/status").json()["stale"] is False


async def test_stale_when_raw_exists_but_wiki_never_compiled(client) -> None:
    """Documents ingested but no wiki at all: compiling would help."""
    await _seed(("raw", T0))

    body = client.get("/wiki/status").json()

    assert body["stale"] is True
    assert body["wiki_updated_at"] is None


async def test_not_stale_with_empty_corpus(client) -> None:
    """Nothing ingested: nothing to compile, no hint."""
    await _seed()

    body = client.get("/wiki/status").json()

    assert body["stale"] is False
    assert body["raw_updated_at"] is None


def test_status_survives_database_errors(monkeypatch) -> None:
    """If the DB probe fails, status still answers with staleness unknown."""
    import app.api.wiki as wiki_api
    from app.main import app

    async def boom(_session):
        raise RuntimeError("db down")

    monkeypatch.setattr(wiki_api, "read_wiki_freshness", boom)
    body = TestClient(app).get("/wiki/status").json()

    assert body["state"] in {"idle", "running", "done", "error"}
    assert body["stale"] is None


@pytest.mark.parametrize(
    ("raw_at", "wiki_at", "has_index", "stale"),
    [
        (None, None, False, False),  # nothing indexed: nothing to be behind
        (T0, None, False, True),  # documents but never compiled
        (T0, T0 + timedelta(minutes=1), True, False),  # compiled after
        (T0 + timedelta(minutes=1), T0, True, True),  # documents changed since
        (T0, T0 + timedelta(minutes=1), False, True),  # a page was removed (#175)
    ],
)
def test_one_staleness_rule_for_status_and_knowledge(
    raw_at, wiki_at, has_index, stale
) -> None:
    """``/wiki/status`` and the Indexed files view share this rule (#255)."""
    from app.services.knowledge_index import WikiFreshness

    freshness = WikiFreshness(raw_at=raw_at, wiki_at=wiki_at, has_index=has_index)

    assert freshness.stale is stale
