"""Integration tests for the user-facing "Indexed files" API (#183).

``/knowledge/*`` lets a user see, inside the app, what the knowledge base
holds: how many files and passages, whether the wiki is current, which
files are indexed, and the passages of one file in reading order. It is
read-only and needs no token (unlike ``/admin/*``, #161), so the contract
pinned here is mostly about *what it may show*:

* only the user's own documents (``raw`` chunks), named by the path a
  citation would use; generated ``wiki/...`` page paths never appear and
  cannot be addressed;
* no ids, vectors or embeddings in any body;
* passages come back in reading order, paginated with bounded limits;
* a file deleted on disk and re-synced disappears from the view (#175).

Every test runs against real rows in the test Postgres (``require_db``).
"""

from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.models.chunk import ChunkRecord
from app.models.source import SourceRecord
from tests.eval.test_golden_set_fast import HashEmbeddings

UTC = timezone.utc
EARLIER = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LATER = EARLIER + timedelta(hours=2)


# ---------------------------------------------------------------------------
# Fixtures and seed helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def client(require_db) -> Iterator[TestClient]:
    """App client against the migrated test database."""
    from app.main import app

    yield TestClient(app)


async def _wipe() -> None:
    """Delete every chunk and source row."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        await session.execute(delete(ChunkRecord))
        await session.execute(delete(SourceRecord))


@pytest.fixture(autouse=True)
async def _clean(require_db, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Empty tables around each test; fake embeddings for real syncs."""
    import app.services.ingestion as ingestion_module
    from app.core.database import init_db

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: HashEmbeddings())
    await init_db()
    await _wipe()
    yield
    await _wipe()


def _chunk(
    file_path: str,
    index: int,
    text: str,
    *,
    namespace: str = "raw",
    page: int = 1,
    at: datetime = EARLIER,
) -> ChunkRecord:
    """One indexed chunk with a zero vector (content is what tests read)."""
    return ChunkRecord(
        file_path=file_path,
        page_number=page,
        chunk_index=index,
        source_type="local",
        namespace=namespace,
        file_hash="0" * 64,
        indexed_at=at,
        content=text,
        embedding=[0.0] * 768,
    )


async def _seed(*chunks: ChunkRecord) -> None:
    """Insert ``chunks`` in one transaction."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        session.add_all(list(chunks))


async def _seed_corpus() -> None:
    """Two documents (one a two-page PDF) plus a compiled wiki for one."""
    await _seed(
        _chunk("notes/a.md", 0, "alpha one"),
        _chunk("notes/a.md", 1, "alpha two", at=LATER),
        # Inserted out of reading order on purpose: page 2 before page 1.
        _chunk("reports/q3.pdf", 0, "page two text", page=2),
        _chunk("reports/q3.pdf", 0, "page one text", page=1),
        _chunk("wiki/notes/a.md", 0, "wiki alpha", namespace="wiki", at=LATER),
        _chunk("wiki/index.md", 0, "wiki index", namespace="wiki", at=LATER),
    )


# ---------------------------------------------------------------------------
# GET /knowledge/summary
# ---------------------------------------------------------------------------


def test_summary_of_an_empty_knowledge_base(client: TestClient) -> None:
    """Nothing indexed: zero counts and a wiki that was never compiled."""
    response = client.get("/knowledge/summary")

    assert response.status_code == 200
    assert response.json() == {
        "files": 0,
        "passages": 0,
        "wiki": {"state": "not_compiled", "pages": 0, "compiled_at": None},
        "contextual_retrieval": {"enabled": False, "files_with_context": 0},
    }


async def test_summary_counts_documents_not_wiki_pages(client: TestClient) -> None:
    """Files and passages count the user's documents; pages exclude the index."""
    await _seed_corpus()

    body = client.get("/knowledge/summary").json()

    assert body["files"] == 2
    assert body["passages"] == 4
    assert body["wiki"]["pages"] == 1
    assert body["wiki"]["state"] == "up_to_date"
    assert body["wiki"]["compiled_at"].startswith("2026-12-01T11:00:00")


async def test_summary_wiki_is_stale_when_documents_changed_after_compile(
    client: TestClient,
) -> None:
    """Same rule as ``/wiki/status`` (#52): a newer raw chunk means stale."""
    await _seed(
        _chunk("wiki/notes/a.md", 0, "wiki alpha", namespace="wiki"),
        _chunk("wiki/index.md", 0, "wiki index", namespace="wiki"),
        _chunk("notes/a.md", 0, "edited after the compile", at=LATER),
    )

    assert client.get("/knowledge/summary").json()["wiki"]["state"] == "stale"


async def test_summary_wiki_is_stale_when_its_index_is_gone(
    client: TestClient,
) -> None:
    """A deletion removes the index page, which marks the wiki stale (#175)."""
    await _seed(
        _chunk("notes/a.md", 0, "alpha"),
        _chunk("wiki/notes/a.md", 0, "wiki alpha", namespace="wiki", at=LATER),
    )

    assert client.get("/knowledge/summary").json()["wiki"]["state"] == "stale"


# ---------------------------------------------------------------------------
# GET /knowledge/files
# ---------------------------------------------------------------------------


def test_files_of_an_empty_knowledge_base(client: TestClient) -> None:
    """Nothing indexed: an empty list, not an error."""
    response = client.get("/knowledge/files")

    assert response.status_code == 200
    assert response.json() == {"files": []}


async def test_files_lists_each_document_once_with_its_details(
    client: TestClient,
) -> None:
    """Path, passage count, newest indexed time and the wiki flag, by path."""
    await _seed_corpus()

    files = client.get("/knowledge/files").json()["files"]

    assert [item["file_path"] for item in files] == ["notes/a.md", "reports/q3.pdf"]
    first, second = files
    assert first["passages"] == 2
    assert first["indexed_at"].startswith("2026-12-01T11:00:00")
    assert first["has_wiki_page"] is True
    assert second["passages"] == 2
    assert second["has_wiki_page"] is False
    assert set(first) == {"file_path", "passages", "indexed_at", "has_wiki_page"}


async def test_files_never_name_generated_wiki_pages(client: TestClient) -> None:
    """Wiki pages are reported as a flag on their document, not as files."""
    await _seed_corpus()

    response = client.get("/knowledge/files")

    assert "wiki/" not in response.text


# ---------------------------------------------------------------------------
# GET /knowledge/files/passages
# ---------------------------------------------------------------------------


async def test_passages_come_back_in_reading_order(client: TestClient) -> None:
    """Page, then chunk order; the text is what was indexed."""
    await _seed_corpus()

    response = client.get(
        "/knowledge/files/passages", params={"file_path": "reports/q3.pdf"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["file_path"] == "reports/q3.pdf"
    assert body["total"] == 2
    assert body["offset"] == 0
    assert [p["text"] for p in body["passages"]] == ["page one text", "page two text"]
    assert [p["page_number"] for p in body["passages"]] == [1, 2]
    assert set(body["passages"][0]) == {"page_number", "chunk_index", "text"}


async def test_passages_paginate_with_offset_and_limit(client: TestClient) -> None:
    """``offset``/``limit`` walk the file; past the end is an empty page."""
    await _seed(*[_chunk("long.md", i, f"passage {i}") for i in range(5)])

    def page(offset: int, limit: int) -> dict:
        return client.get(
            "/knowledge/files/passages",
            params={"file_path": "long.md", "offset": offset, "limit": limit},
        ).json()

    first, second, last, beyond = page(0, 2), page(2, 2), page(4, 2), page(9, 2)

    assert [p["chunk_index"] for p in first["passages"]] == [0, 1]
    assert [p["chunk_index"] for p in second["passages"]] == [2, 3]
    assert [p["chunk_index"] for p in last["passages"]] == [4]
    assert beyond["passages"] == []
    assert {first["total"], beyond["total"]} == {5}
    assert first["limit"] == 2


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ],
)
async def test_passage_paging_bounds_are_enforced(
    client: TestClient, params: dict
) -> None:
    """Out-of-range paging is rejected rather than clamped silently."""
    await _seed(_chunk("a.md", 0, "alpha"))

    response = client.get(
        "/knowledge/files/passages", params={"file_path": "a.md", **params}
    )

    assert response.status_code == 422


def test_passages_require_a_file_path(client: TestClient) -> None:
    """There is no "every passage" mode; that is what /admin/chunks is for."""
    assert client.get("/knowledge/files/passages").status_code == 422


@pytest.mark.parametrize("path", ["missing.md", "wiki/notes/a.md", "wiki/index.md"])
async def test_passages_of_a_path_that_is_not_an_indexed_document_404(
    client: TestClient, path: str
) -> None:
    """Unknown paths and internal wiki page paths are both "not indexed"."""
    await _seed_corpus()

    response = client.get("/knowledge/files/passages", params={"file_path": path})

    assert response.status_code == 404
    assert response.json() == {"detail": "File is not indexed"}


async def test_no_body_carries_ids_or_vectors(client: TestClient) -> None:
    """Read-only view of text: never a UUID, source id or embedding."""
    await _seed_corpus()

    bodies = [
        client.get("/knowledge/summary").text,
        client.get("/knowledge/files").text,
        client.get(
            "/knowledge/files/passages", params={"file_path": "notes/a.md"}
        ).text,
    ]

    for text in bodies:
        assert "embedding" not in text
        assert "source_id" not in text
        assert '"id"' not in text


# ---------------------------------------------------------------------------
# Deleted on disk + re-synced -> gone from the view (#175)
# ---------------------------------------------------------------------------


async def test_file_deleted_and_resynced_disappears(
    client: TestClient, tmp_path: Path
) -> None:
    """The view reads the index, so reconciliation shows up immediately."""
    import app.api.sources as sources_api

    vault = tmp_path / "notes"
    vault.mkdir()
    (vault / "keep.md").write_text("A note that stays.", encoding="utf-8")
    (vault / "gone.md").write_text("A note that will be deleted.", encoding="utf-8")
    created = client.post(
        "/sources",
        json={"label": "Notes", "source": {"type": "local", "folder_path": str(vault)}},
    ).json()
    await sources_api._run_source_sync(created["id"])
    listed = [f["file_path"] for f in client.get("/knowledge/files").json()["files"]]
    assert listed == ["gone.md", "keep.md"]

    (vault / "gone.md").unlink()
    await sources_api._run_source_sync(created["id"])

    files = client.get("/knowledge/files").json()["files"]
    assert [f["file_path"] for f in files] == ["keep.md"]
    assert client.get("/knowledge/summary").json()["files"] == 1
    missing = client.get("/knowledge/files/passages", params={"file_path": "gone.md"})
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# Same origin protections as the rest of the API
# ---------------------------------------------------------------------------


def test_cors_does_not_hand_passages_to_another_origin(client: TestClient) -> None:
    """A page on another origin gets no CORS grant to read the response."""
    response = client.get(
        "/knowledge/files", headers={"Origin": "https://evil.example"}
    )

    assert "access-control-allow-origin" not in response.headers
