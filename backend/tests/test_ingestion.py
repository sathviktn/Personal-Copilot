"""Tests for the end-to-end ingestion service.

These tests focus on service contracts that sit above raw parsing and
chunking: per-file status reporting, skip-on-failure semantics, and the
summary shape consumed by the frontend artifacts panel.
"""

import inspect
from pathlib import Path

import pytest
from sqlalchemy import func, select


class FakeEmbeddings:
    """Deterministic embedding stub for ingestion tests."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.01] * 768 for _ in texts]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)


class ShortEmbeddings:
    """Embedding stub that simulates a provider returning too few vectors."""

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return []


def test_ingest_file_uses_posix_relative_paths() -> None:
    """Stored logical file paths should not depend on host path separators."""
    from app.services.ingestion import IngestService

    source = inspect.getsource(IngestService._ingest_file)

    assert "relative_to(connector.root_path).as_posix()" in source


@pytest.mark.asyncio
async def test_ingest_folder_reports_file_results(
    require_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful ingest returns per-file artifact rows for the UI."""
    from conftest import reset_chunks_table

    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    await reset_chunks_table()
    (tmp_path / "notes.md").write_text("# Notes\n\nLocal RAG memory.", encoding="utf-8")

    result = await IngestService().ingest_folder(tmp_path)

    assert result["status"] == "ok"
    assert result["documents"] == 1
    assert result["files"] == [
        {
            "file_path": "notes.md",
            "status": "ingested",
            "chunks": 1,
            "error": None,
        }
    ]


@pytest.mark.asyncio
async def test_ingest_folder_skips_failed_file(
    require_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unreadable/invalid file does not prevent other files from indexing."""
    from conftest import reset_chunks_table

    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    await reset_chunks_table()
    (tmp_path / "good.md").write_text(
        "# Good\n\nThis file should index.", encoding="utf-8"
    )
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00\x00")

    result = await IngestService().ingest_folder(tmp_path)

    statuses = {item["file_path"]: item["status"] for item in result["files"]}
    assert result["status"] == "partial"
    assert statuses["good.md"] == "ingested"
    assert statuses["bad.md"] == "failed"


@pytest.mark.asyncio
async def test_reingesting_empty_file_deletes_stale_chunks(
    require_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file cleared to empty text must remove its previous chunks."""
    from conftest import reset_chunks_table

    import app.services.ingestion as ingestion_module
    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord
    from app.services.ingestion import IngestService

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    await reset_chunks_table()
    note = tmp_path / "notes.md"
    note.write_text("# Notes\n\nThis file has content.", encoding="utf-8")

    first = await IngestService().ingest_folder(tmp_path)
    note.write_text("", encoding="utf-8")
    second = await IngestService().ingest_folder(tmp_path)

    async with AsyncSessionLocal() as session:
        count = await session.scalar(
            select(func.count()).where(ChunkRecord.file_path == "notes.md")
        )

    assert first["files"][0]["chunks"] == 1
    assert second["files"] == [
        {
            "file_path": "notes.md",
            "status": "ingested",
            "chunks": 0,
            "error": None,
        }
    ]
    assert count == 0


@pytest.mark.asyncio
async def test_ingest_folder_fails_on_embedding_vector_count_mismatch(
    require_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mismatched chunk/vector counts must fail instead of truncating silently."""
    from conftest import reset_chunks_table

    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: ShortEmbeddings())
    await reset_chunks_table()
    (tmp_path / "notes.md").write_text("# Notes\n\nLocal RAG memory.", encoding="utf-8")

    result = await IngestService().ingest_folder(tmp_path)

    assert result["status"] == "partial"
    assert result["files"][0]["status"] == "failed"
    assert "zip" in result["files"][0]["error"].lower()
