"""Robustness of the ``/sources`` routes and folder scans (#259).

A live test on the Compose stack found five defects, each pinned here:

* A Google Drive typed source could be created and synced while
  ``GOOGLE_DRIVE_ENABLED=false``; every other Drive route answers 404.
* A malformed source id raised ``ValueError`` (500) and left a progress entry.
* Deleting a source while its sync ran left the passages that sync kept
  writing, owned by no source and still answerable. Delete is now refused
  with 409 until the sync ends.
* Two quick sync requests could both start a job: the "already running"
  check and the mark were split by an ``await``.
* One symlink pointing outside a source folder failed the whole sync and
  stored an absolute host path in the source's error. It is now skipped
  and reported per file, and the rest of the folder is ingested.

The concurrency tests drive the app in the test's own event loop through
``httpx.ASGITransport`` and hold a sync open with an embedder gated on an
``asyncio.Event``, so no test depends on sleeps or timing.
"""

import asyncio
import os
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from tests.test_api import FakeEmbeddings

LINK_SKIPPED = "link points outside the folder"


@pytest.fixture
def client(require_db) -> TestClient:
    """Synchronous client; runs a route's background tasks before returning."""
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(autouse=True)
async def _clean_state(require_db) -> None:
    """Start every test with no sources, no chunks and no live progress."""
    from sqlalchemy import delete

    import app.api.sources as sources_api
    from app.core.database import AsyncSessionLocal, init_db
    from app.models.chunk import ChunkRecord
    from app.models.source import SourceRecord

    await init_db()
    async with AsyncSessionLocal() as session:
        await session.execute(delete(ChunkRecord))
        await session.execute(delete(SourceRecord))
        await session.commit()
    sources_api._source_progress.clear()


def _patch_embeddings(monkeypatch: pytest.MonkeyPatch, embeddings=None) -> None:
    """Swap the Ollama embedder for a deterministic fake."""
    import app.services.ingestion as ingestion_module

    fake = embeddings or FakeEmbeddings()
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: fake)


class GatedEmbeddings(FakeEmbeddings):
    """Fake embedder that blocks every call until ``release`` is set.

    ``entered`` is set on the first call, so a test knows the sync is
    mid-ingest (rows about to be written) before it acts.
    """

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.entered.set()
        await self.release.wait()
        return self.embed_documents(texts)


def _async_client() -> httpx.AsyncClient:
    """Client that runs the app in this test's own event loop."""
    from app.main import app

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    )


async def _insert_source(**fields) -> str:
    """Write a source row directly (no sync) and return its id."""
    from app.core.database import AsyncSessionLocal
    from app.models.source import SourceRecord

    async with AsyncSessionLocal() as session:
        row = SourceRecord(label="Probe", **fields)
        session.add(row)
        await session.commit()
        return str(row.id)


async def _chunk_paths(source_id: str) -> list[str]:
    """Every raw chunk path the index holds for one source."""
    from sqlalchemy import select

    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord

    async with AsyncSessionLocal() as session:
        rows = await session.execute(
            select(ChunkRecord.file_path).where(
                ChunkRecord.source_id == UUID(source_id)
            )
        )
        return sorted(rows.scalars())


def _vault(tmp_path: Path, *names: str) -> Path:
    """A folder of small markdown notes."""
    vault = tmp_path / "notes"
    vault.mkdir()
    for name in names:
        (vault / name).write_text(f"Note {name} for the copilot.", encoding="utf-8")
    return vault


# --- 1. Google Drive gate ---------------------------------------------------


async def test_drive_source_create_is_404_while_drive_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No row is stored and no sync starts for a Drive source with Drive off."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "google_drive_enabled", False)

    resp = client.post(
        "/sources",
        json={"label": "Drive", "source": {"type": "google_drive", "folder_id": "f1"}},
    )

    assert resp.status_code == 404
    assert client.get("/sources").json()["sources"] == []


async def test_drive_source_sync_is_404_while_drive_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Drive row stored earlier cannot be synced once Drive is turned off."""
    import app.api.sources as sources_api
    from app.core.config import settings

    monkeypatch.setattr(settings, "google_drive_enabled", False)
    source_id = await _insert_source(type="google_drive", folder_id="f1")

    resp = client.post(f"/sources/{source_id}/sync")

    assert resp.status_code == 404
    store = sources_api._source_progress.get(source_id)
    assert store is None or store["state"] != "running"


# --- 2. Malformed ids -------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/sources/not-a-uuid/sync"), ("delete", "/sources/not-a-uuid")],
)
async def test_malformed_source_id_is_404(
    client: TestClient, method: str, path: str
) -> None:
    """A malformed id is "not found", never a 500, and leaves no progress entry."""
    import app.api.sources as sources_api

    resp = getattr(client, method)(path)

    assert resp.status_code == 404
    assert "not-a-uuid" not in sources_api._source_progress


# --- 3. Delete while syncing ------------------------------------------------


async def test_delete_while_syncing_is_refused_and_leaves_no_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """409 while the sync writes; the admin guard sees it; a later delete is clean."""
    import app.api.admin as admin_api
    import app.api.sources as sources_api

    gate = GatedEmbeddings()
    _patch_embeddings(monkeypatch, gate)
    vault = _vault(tmp_path, "a.md", "b.md")
    source_id = await _insert_source(type="local", folder_path=str(vault))
    sync = asyncio.create_task(sources_api._run_source_sync(source_id))
    await asyncio.wait_for(gate.entered.wait(), timeout=10)

    async with _async_client() as api:
        refused = await api.delete(f"/sources/{source_id}")
        assert refused.status_code == 409
        assert "syncing" in refused.json()["detail"]
        assert "source sync" in admin_api._running_jobs()

        gate.release.set()
        await asyncio.wait_for(sync, timeout=10)
        assert await _chunk_paths(source_id) == ["a.md", "b.md"]

        deleted = await api.delete(f"/sources/{source_id}")
    assert deleted.status_code == 204
    assert await _chunk_paths(source_id) == []


async def test_sync_is_refused_while_the_source_is_being_deleted(
    client: TestClient, tmp_path: Path
) -> None:
    """A delete claims the source first, so no sync can start under it."""
    import app.api.sources as sources_api

    source_id = await _insert_source(type="local", folder_path=str(_vault(tmp_path)))
    sources_api._progress_store(source_id).reset(state="deleting")

    resp = client.post(f"/sources/{source_id}/sync")

    assert resp.status_code == 409
    assert sources_api._source_progress[source_id]["state"] == "deleting"


async def test_failed_delete_releases_the_source(client: TestClient) -> None:
    """A 404 delete leaves no claim behind (nothing stays "deleting")."""
    import app.api.sources as sources_api

    missing = "00000000-0000-0000-0000-000000000000"

    assert client.delete(f"/sources/{missing}").status_code == 404
    assert missing not in sources_api._source_progress


# --- 4. Two syncs at once ---------------------------------------------------


async def test_two_concurrent_sync_requests_start_one_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of two simultaneous requests one starts the sync, the other gets 409."""
    import app.api.sources as sources_api

    started: list[str] = []

    async def record_sync(source_id: str) -> None:
        started.append(source_id)

    monkeypatch.setattr(sources_api, "_run_source_sync", record_sync)
    source_id = await _insert_source(type="local", folder_path=str(_vault(tmp_path)))

    async with _async_client() as api:
        first, second = await asyncio.gather(
            api.post(f"/sources/{source_id}/sync"),
            api.post(f"/sources/{source_id}/sync"),
        )

    assert sorted([first.status_code, second.status_code]) == [200, 409]
    assert started == [source_id]


async def test_sync_of_unknown_source_releases_the_claim(client: TestClient) -> None:
    """A 404 sync does not leave the id marked running."""
    import app.api.sources as sources_api

    missing = "00000000-0000-0000-0000-000000000000"

    assert client.post(f"/sources/{missing}/sync").status_code == 404
    assert missing not in sources_api._source_progress


# --- 5. Outward symlinks ----------------------------------------------------


def _vault_with_outward_link(tmp_path: Path) -> tuple[Path, Path]:
    """Two notes plus ``outside.md`` linking to a file outside the folder."""
    vault = _vault(tmp_path, "a.md", "b.md")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = elsewhere / "private.md"
    target.write_text("Text that must never be indexed.", encoding="utf-8")
    os.symlink(target, vault / "outside.md")
    return vault, target


async def test_ingest_folder_skips_an_outward_link(
    require_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link is reported as skipped, is not "present", and the rest ingests."""
    from app.services.ingestion import IngestService

    _patch_embeddings(monkeypatch)
    vault, _ = _vault_with_outward_link(tmp_path)

    result = await IngestService().ingest_folder(vault)

    by_path = {item["file_path"]: item for item in result["files"]}
    assert by_path["outside.md"]["status"] == "skipped"
    assert by_path["outside.md"]["error"] == LINK_SKIPPED
    assert by_path["a.md"]["status"] == by_path["b.md"]["status"] == "ingested"
    assert sorted(result["present"]) == ["a.md", "b.md"]


def test_present_relative_paths_skips_an_outward_link(tmp_path: Path) -> None:
    """The reconcile listing ignores the link instead of raising ValueError."""
    from app.services.reconcile import present_relative_paths

    vault, _ = _vault_with_outward_link(tmp_path)

    assert present_relative_paths(vault) == {"a.md", "b.md"}


async def test_ingest_local_path_skips_an_outward_link(
    require_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher's single-file path skips the link too, with nothing stored."""
    from app.services.ingestion import IngestService

    _patch_embeddings(monkeypatch)
    vault, _ = _vault_with_outward_link(tmp_path)

    result = await IngestService().ingest_local_path(vault, vault / "outside.md")

    assert result["status"] == "skipped"
    assert result["file_path"] == "outside.md"


async def test_source_sync_with_outward_link_reports_it_without_host_paths(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rest of the folder ingests; the stored error names only ``outside.md``."""
    import app.api.sources as sources_api

    _patch_embeddings(monkeypatch)
    vault, target = _vault_with_outward_link(tmp_path)
    source_id = await _insert_source(type="local", folder_path=str(vault))

    await sources_api._run_source_sync(source_id)

    assert await _chunk_paths(source_id) == ["a.md", "b.md"]
    [source] = client.get("/sources").json()["sources"]
    assert "outside.md" in source["error"]
    assert LINK_SKIPPED in source["error"]
    assert str(target) not in source["error"]
    assert str(tmp_path) not in source["error"]
    assert source["documents"] == 2


async def test_per_file_error_is_stored_relative_to_the_folder(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loader error quoting the absolute file path is stored source-relative."""
    import app.api.sources as sources_api
    from app.connectors.local_folder import LocalFolderConnector

    _patch_embeddings(monkeypatch)
    vault = _vault(tmp_path, "a.md")

    def unreadable(self, file_path: Path) -> list:
        raise OSError(f"cannot read {Path(file_path).resolve()}")

    monkeypatch.setattr(LocalFolderConnector, "load_file", unreadable)
    source_id = await _insert_source(type="local", folder_path=str(vault))

    await sources_api._run_source_sync(source_id)

    [source] = client.get("/sources").json()["sources"]
    assert source["status"] == "error"
    assert "a.md" in source["error"]
    assert str(tmp_path) not in source["error"]
    assert str(tmp_path.resolve()) not in source["error"]


# --- Watcher loop -----------------------------------------------------------


async def test_watcher_reconcile_survives_an_unexpected_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure reconciling one folder is logged; the poll loop still starts."""
    import app.api.watcher as watcher_api

    vault = _vault(tmp_path, "a.md")
    await _insert_source(type="local", folder_path=str(vault))

    def broken_listing(folder_path: Path) -> set[str]:
        raise ValueError("unexpected listing failure")

    monkeypatch.setattr(watcher_api, "present_relative_paths", broken_listing)

    assert await watcher_api._reconcile_watched_folder(vault) == []
