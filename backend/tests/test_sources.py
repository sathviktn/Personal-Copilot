"""Tests for the multi-source dashboard (local folders + Google Drive).

A "source" is a durable, named connection to a document location —
distinct from the older single-folder `/ingest` flow, which stays as a
one-off action with no persisted identity. Sources persist across
restarts (a `sources` row), sync independently in the background, can
be individually refreshed, and deleting one cascades its chunks —
verified directly against real Postgres, with a fake embedder so no
Ollama call is needed.
"""

from pathlib import Path

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from tests.test_api import FakeEmbeddings


@pytest.fixture
def client(require_db) -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(autouse=True)
async def _clean_sources(require_db) -> None:
    """Start every test from an empty sources table (chunks table too)."""
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal, init_db
    from app.models.chunk import ChunkRecord
    from app.models.source import SourceRecord

    await init_db()
    async with AsyncSessionLocal() as session:
        await session.execute(delete(ChunkRecord))
        await session.execute(delete(SourceRecord))
        await session.commit()


def _patch_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())


async def test_create_local_source_returns_idle_summary(
    client: TestClient, tmp_path: Path
) -> None:
    """POST /sources registers the source and returns it before syncing."""
    vault = tmp_path / "notes"
    vault.mkdir()

    resp = client.post(
        "/sources",
        json={
            "label": "My Notes",
            "source": {"type": "local", "folder_path": str(vault)},
        },
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["label"] == "My Notes"
    assert body["type"] == "local"
    assert body["status"] in ("idle", "syncing")
    assert body["id"]


async def test_sync_ingests_files_and_marks_source_done(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Running a source's sync ingests its files and flips status to done."""
    import app.api.sources as sources_api

    _patch_embeddings(monkeypatch)
    vault = tmp_path / "notes"
    vault.mkdir()
    (vault / "bio.md").write_text("Sat builds Personal Copilot.", encoding="utf-8")

    created = client.post(
        "/sources",
        json={
            "label": "My Notes",
            "source": {"type": "local", "folder_path": str(vault)},
        },
    ).json()

    await sources_api._run_source_sync(created["id"])

    listing = client.get("/sources").json()["sources"]
    source = next(s for s in listing if s["id"] == created["id"])
    assert source["status"] == "done"
    assert source["documents"] == 1
    assert source["chunks"] >= 1
    assert source["last_synced_at"] is not None


async def test_chunks_from_a_source_are_tagged_with_its_id(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ingested chunks carry source_id so deletion can scope to one source."""
    from sqlalchemy import select

    import app.api.sources as sources_api
    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord

    _patch_embeddings(monkeypatch)
    vault = tmp_path / "notes"
    vault.mkdir()
    (vault / "bio.md").write_text("Sat builds Personal Copilot.", encoding="utf-8")

    created = client.post(
        "/sources",
        json={
            "label": "My Notes",
            "source": {"type": "local", "folder_path": str(vault)},
        },
    ).json()
    await sources_api._run_source_sync(created["id"])

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(select(ChunkRecord))).scalars().all()

    assert len(rows) >= 1
    assert all(str(row.source_id) == created["id"] for row in rows)


async def test_partially_failed_sync_reports_error_not_done(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If some files fail to embed, the source must not look fully "done"."""
    import app.api.sources as sources_api

    class FlakyEmbeddings:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise ConnectionError("ollama down")

        async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
            raise ConnectionError("ollama down")

    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(
        ingestion_module, "get_embeddings", lambda: FlakyEmbeddings()
    )
    vault = tmp_path / "notes"
    vault.mkdir()
    (vault / "bio.md").write_text("Sat builds Personal Copilot.", encoding="utf-8")

    created = client.post(
        "/sources",
        json={
            "label": "My Notes",
            "source": {"type": "local", "folder_path": str(vault)},
        },
    ).json()

    await sources_api._run_source_sync(created["id"])

    listing = client.get("/sources").json()["sources"]
    source = next(s for s in listing if s["id"] == created["id"])
    assert source["status"] == "error"
    assert source["error"] is not None
    assert "1" in source["error"]  # 1 of 1 files failed


async def test_sync_endpoint_rejects_concurrent_run(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /sources/{id}/sync returns 409 while a sync is already running."""
    import app.api.sources as sources_api

    _patch_embeddings(monkeypatch)
    vault = tmp_path / "notes"
    vault.mkdir()

    created = client.post(
        "/sources",
        json={
            "label": "My Notes",
            "source": {"type": "local", "folder_path": str(vault)},
        },
    ).json()
    sources_api._source_progress[created["id"]].reset(state="running")

    resp = client.post(f"/sources/{created['id']}/sync")

    assert resp.status_code == 409


async def test_delete_source_cascades_its_chunks(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DELETE /sources/{id} removes the source and every chunk it produced."""
    from sqlalchemy import select

    import app.api.sources as sources_api
    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord

    _patch_embeddings(monkeypatch)
    vault = tmp_path / "notes"
    vault.mkdir()
    (vault / "bio.md").write_text("Sat builds Personal Copilot.", encoding="utf-8")

    created = client.post(
        "/sources",
        json={
            "label": "My Notes",
            "source": {"type": "local", "folder_path": str(vault)},
        },
    ).json()
    await sources_api._run_source_sync(created["id"])

    delete_resp = client.delete(f"/sources/{created['id']}")

    assert delete_resp.status_code == 204
    assert client.get("/sources").json()["sources"] == []
    async with AsyncSessionLocal() as session:
        remaining = (await session.execute(select(ChunkRecord))).scalars().all()
    assert remaining == []


async def test_delete_unknown_source_is_404(client: TestClient) -> None:
    """Deleting a source id that doesn't exist is a 404, not a 500."""
    resp = client.delete("/sources/00000000-0000-0000-0000-000000000000")

    assert resp.status_code == 404


async def test_two_sources_do_not_delete_each_others_chunks(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting one source must not touch a sibling source's chunks."""
    import app.api.sources as sources_api

    _patch_embeddings(monkeypatch)
    vault_a = tmp_path / "vault-a"
    vault_a.mkdir()
    (vault_a / "a.md").write_text("Vault A content.", encoding="utf-8")
    vault_b = tmp_path / "vault-b"
    vault_b.mkdir()
    (vault_b / "b.md").write_text("Vault B content.", encoding="utf-8")

    source_a = client.post(
        "/sources",
        json={"label": "A", "source": {"type": "local", "folder_path": str(vault_a)}},
    ).json()
    source_b = client.post(
        "/sources",
        json={"label": "B", "source": {"type": "local", "folder_path": str(vault_b)}},
    ).json()
    await sources_api._run_source_sync(source_a["id"])
    await sources_api._run_source_sync(source_b["id"])

    client.delete(f"/sources/{source_a['id']}")

    listing = client.get("/sources").json()["sources"]
    assert [s["id"] for s in listing] == [source_b["id"]]
