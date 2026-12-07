"""Tests for the end-to-end ingestion service.

These tests focus on service contracts that sit above raw parsing and
chunking: per-file status reporting, skip-on-failure semantics, and the
summary shape consumed by the frontend artifacts panel.
"""

import asyncio
from pathlib import Path

import pytest
from langchain_core.documents import Document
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


class RecordingEmbeddings:
    """Embedding stub that records each batch request size."""

    def __init__(self) -> None:
        self.batch_sizes: list[int] = []

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.batch_sizes.append(len(texts))
        return [[0.01] * 768 for _ in texts]


def test_get_embeddings_uses_configured_model_and_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Embedding client construction should be covered without live Ollama."""
    import app.services.ingestion as ingestion_module

    captured: dict[str, str] = {}

    class CapturingOllamaEmbeddings:
        def __init__(self, model: str, base_url: str) -> None:
            captured["model"] = model
            captured["base_url"] = base_url

    monkeypatch.setattr(
        ingestion_module,
        "OllamaEmbeddings",
        CapturingOllamaEmbeddings,
    )

    embeddings = ingestion_module.get_embeddings()

    assert isinstance(embeddings, CapturingOllamaEmbeddings)
    assert captured == {
        "model": ingestion_module.settings.embed_model,
        "base_url": ingestion_module.settings.ollama_base_url,
    }


class FakeTx:
    """Async context manager used by fake DB sessions."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class FakeSession:
    """Small AsyncSession stand-in for unit tests that avoid Postgres."""

    def __init__(self) -> None:
        self.executed = []
        self.added = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    def begin(self) -> FakeTx:
        return FakeTx()

    async def execute(self, stmt) -> None:
        self.executed.append(stmt)

    def add_all(self, records) -> None:
        self.added.extend(list(records))


@pytest.mark.asyncio
async def test_embed_chunks_batches_large_files() -> None:
    """Large files should not send every chunk to Ollama in one request."""
    from app.services.ingestion import _embed_chunks_batched

    embeddings = RecordingEmbeddings()
    chunks = [
        Document(page_content=f"chunk {index}", metadata={}) for index in range(65)
    ]

    vectors = await _embed_chunks_batched(chunks, embeddings, batch_size=32)

    assert embeddings.batch_sizes == [32, 32, 1]
    assert len(vectors) == 65


@pytest.mark.asyncio
async def test_ingest_file_writes_successful_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_ingest_file should delete stale rows and add fresh chunk records."""
    import app.services.ingestion as ingestion_module
    from app.connectors.local_folder import LocalFolderConnector
    from app.services.ingestion import IngestService

    note = tmp_path / "notes.md"
    note.write_text("# Notes\n\nLocal RAG memory.", encoding="utf-8")
    connector = LocalFolderConnector(tmp_path)
    fake_session = FakeSession()
    monkeypatch.setattr(ingestion_module, "AsyncSessionLocal", lambda: fake_session)

    result = await IngestService()._ingest_file(
        note,
        connector,
        FakeEmbeddings(),
        source_type="local",
    )

    assert result["status"] == "ingested"
    assert result["file_path"] == "notes.md"
    assert result["chunks"] == 1
    assert len(fake_session.added) == 1


@pytest.mark.asyncio
async def test_ingest_file_deletes_stale_rows_for_empty_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty supported files still clear previously indexed chunks."""
    import app.services.ingestion as ingestion_module
    from app.connectors.local_folder import LocalFolderConnector
    from app.services.ingestion import IngestService

    note = tmp_path / "empty.md"
    note.write_text("", encoding="utf-8")
    connector = LocalFolderConnector(tmp_path)
    fake_session = FakeSession()
    monkeypatch.setattr(ingestion_module, "AsyncSessionLocal", lambda: fake_session)

    result = await IngestService()._ingest_file(
        note,
        connector,
        FakeEmbeddings(),
        source_type="local",
    )

    assert result == {
        "file_path": "empty.md",
        "status": "ingested",
        "chunks": 0,
        "error": None,
    }
    assert fake_session.executed


@pytest.mark.asyncio
async def test_ingest_file_reports_loader_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loader failure should become a failed file artifact."""
    from app.connectors.local_folder import LocalFolderConnector
    from app.services.ingestion import IngestService

    note = tmp_path / "bad.md"
    note.write_text("# Bad", encoding="utf-8")
    connector = LocalFolderConnector(tmp_path)

    def fail_load_file(file_path: Path):
        raise OSError("simulated loader failure")

    monkeypatch.setattr(connector, "load_file", fail_load_file)

    result = await IngestService()._ingest_file(
        note,
        connector,
        FakeEmbeddings(),
        source_type="local",
    )

    assert result["status"] == "failed"
    assert result["file_path"] == "bad.md"
    assert "simulated loader failure" in result["error"]


@pytest.mark.asyncio
async def test_ingest_folder_orchestrates_files_and_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ingest_folder should scan, process files, report progress, and summarize."""
    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    file_paths = [tmp_path / "one.md", tmp_path / "two.md"]

    class FakeConnector:
        def __init__(self, root_path: Path) -> None:
            self.root_path = root_path

        def iter_supported_files(self, strict=False):
            return iter(file_paths)

        def relative_inside(self, file_path):
            return Path(file_path).relative_to(self.root_path).as_posix()

    async def fake_ingest_file(
        self,
        file_path,
        connector,
        embeddings,
        source_type,
        namespace="raw",
        chunk_size=None,
        chunk_overlap=None,
        source_id=None,
    ):
        return {
            "file_path": file_path.name,
            "status": "ingested" if file_path.name == "one.md" else "failed",
            "chunks": 2 if file_path.name == "one.md" else 0,
            "error": None if file_path.name == "one.md" else "bad file",
        }

    events: list[tuple[str, int, int]] = []
    monkeypatch.setattr(ingestion_module, "LocalFolderConnector", FakeConnector)
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: object())
    monkeypatch.setattr(IngestService, "_ingest_file", fake_ingest_file)

    result = await IngestService().ingest_folder(
        tmp_path,
        progress=lambda file_path, done, total: events.append((file_path, done, total)),
    )

    assert events == [("scanned", 0, 2), ("one.md", 1, 2), ("two.md", 2, 2)]
    assert result["status"] == "partial"
    assert result["documents"] == 1


@pytest.mark.asyncio
async def test_ingest_source_uses_async_google_drive_connector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive ingestion should await the connector instead of assuming local files."""
    from app.models.schemas import GoogleDriveSourceConfig
    from app.services.ingestion import IngestService

    class FakeGoogleDriveConnector:
        async def alist_documents(self):
            return [
                Document(
                    page_content="Drive note body",
                    metadata={"source": "Weekly Plan"},
                )
            ]

    captured: dict[str, object] = {}

    async def fake_ingest_documents(
        self,
        chunks,
        namespace="raw",
        progress=None,
        source_id=None,
    ):
        captured["chunks"] = chunks
        captured["namespace"] = namespace
        return {"status": "ok", "documents": 1, "chunks": 1, "files": []}

    monkeypatch.setattr(
        "app.services.ingestion.connector_from_source",
        lambda source: FakeGoogleDriveConnector(),
    )
    monkeypatch.setattr(IngestService, "ingest_documents", fake_ingest_documents)

    result = await IngestService().ingest_source(
        GoogleDriveSourceConfig(folder_id="root")
    )

    assert result["status"] == "ok"
    assert captured["namespace"] == "raw"
    chunks = captured["chunks"]
    assert isinstance(chunks, list)
    assert chunks[0].metadata["source_type"] == "google_drive"
    assert result["chunks"] == 1


async def test_ingest_folder_does_not_swallow_internal_type_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internal TypeErrors from `_ingest_file` should propagate for debugging."""
    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    file_paths = [tmp_path / "notes.md"]

    class FakeConnector:
        def __init__(self, root_path: Path) -> None:
            self.root_path = root_path

        def iter_supported_files(self, strict=False):
            return iter(file_paths)

        def relative_inside(self, file_path):
            return Path(file_path).relative_to(self.root_path).as_posix()

    async def fake_init_db() -> None:
        return None

    async def fake_ingest_file(self, *args, **kwargs):
        if "namespace" in kwargs:
            raise TypeError("internal type mismatch")
        return {
            "file_path": "notes.md",
            "status": "ingested",
            "chunks": 1,
            "error": None,
        }

    monkeypatch.setattr(ingestion_module, "LocalFolderConnector", FakeConnector)
    monkeypatch.setattr("app.core.database.init_db", fake_init_db)
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: object())
    monkeypatch.setattr(IngestService, "_ingest_file", fake_ingest_file)

    with pytest.raises(TypeError, match="internal type mismatch"):
        await IngestService().ingest_folder(tmp_path)


async def test_ingest_local_path_does_not_reinitialize_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Watcher file events should not run DDL after startup initialized schema."""
    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    class FakeConnector:
        def __init__(self, root_path: Path) -> None:
            self.root_path = root_path

    async def fail_init_db() -> None:
        raise AssertionError("watcher file ingest should not call init_db")

    async def fake_ingest_file(self, **kwargs):
        return {
            "file_path": kwargs["file_path"].name,
            "status": "ingested",
            "chunks": 1,
            "error": None,
        }

    monkeypatch.setattr(ingestion_module, "LocalFolderConnector", FakeConnector)
    monkeypatch.setattr("app.core.database.init_db", fail_init_db)
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: object())
    monkeypatch.setattr(IngestService, "_ingest_file", fake_ingest_file)

    result = await IngestService().ingest_local_path(tmp_path, tmp_path / "notes.md")

    assert result["status"] == "ingested"


@pytest.mark.asyncio
async def test_ingest_folder_processes_files_with_bounded_concurrency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Folder ingest should process multiple files concurrently without fan-out."""
    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    file_paths = [tmp_path / f"{index}.md" for index in range(6)]
    active = 0
    max_active = 0

    class FakeConnector:
        def __init__(self, root_path: Path) -> None:
            self.root_path = root_path

        def iter_supported_files(self, strict=False):
            return iter(file_paths)

        def relative_inside(self, file_path):
            return Path(file_path).relative_to(self.root_path).as_posix()

    async def fake_ingest_file(
        self,
        file_path,
        connector,
        embeddings,
        source_type,
        namespace="raw",
        chunk_size=None,
        chunk_overlap=None,
        source_id=None,
    ):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0)
        active -= 1
        return {
            "file_path": file_path.name,
            "status": "ingested",
            "chunks": 1,
            "error": None,
        }

    monkeypatch.setattr(ingestion_module, "LocalFolderConnector", FakeConnector)
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: object())
    monkeypatch.setattr(IngestService, "_ingest_file", fake_ingest_file)

    result = await IngestService().ingest_folder(tmp_path)

    assert result["documents"] == 6
    assert 1 < max_active <= 4


@pytest.mark.asyncio
async def test_ingest_documents_processes_files_with_bounded_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-chunked Drive/wiki ingest should parallelize per-file persistence."""
    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    chunks = [
        Document(
            page_content=f"chunk {index}",
            metadata={
                "file_path": f"{index}.md",
                "source_type": "google_drive",
            },
        )
        for index in range(6)
    ]
    active = 0
    max_active = 0

    async def fake_init_db() -> None:
        return None

    async def fake_embed_chunks_batched(file_chunks, embeddings):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0)
        active -= 1
        return [[0.01] * 768 for _ in file_chunks]

    async def fake_replace_file_chunks(self, **kwargs):
        return None

    monkeypatch.setattr("app.core.database.init_db", fake_init_db)
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: object())
    monkeypatch.setattr(
        ingestion_module, "_embed_chunks_batched", fake_embed_chunks_batched
    )
    monkeypatch.setattr(IngestService, "_replace_file_chunks", fake_replace_file_chunks)

    result = await IngestService().ingest_documents(chunks)

    assert result["documents"] == 6
    assert 1 < max_active <= 4


def test_ingest_file_resolves_mixed_paths_before_relativizing() -> None:
    """Mixed relative and absolute inputs should produce one logical path."""
    from app.services.ingestion import IngestService

    root_path = Path("relative-root")
    file_path = (root_path / "nested" / "notes.md").resolve()

    assert IngestService._relative_path(root_path, file_path) == "nested/notes.md"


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
async def test_reingest_replaces_only_matching_source_type(
    require_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local and Drive rows with the same logical path must not overwrite each other."""
    from conftest import reset_chunks_table

    import app.services.ingestion as ingestion_module
    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord
    from app.services.ingestion import IngestService, chunk_documents

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    await reset_chunks_table()
    service = IngestService()

    await service.ingest_documents(
        chunk_documents(
            [Document(page_content="local first", metadata={"source": "notes.md"})],
            source_type="local",
        )
    )
    await service.ingest_documents(
        chunk_documents(
            [Document(page_content="drive copy", metadata={"source": "notes.md"})],
            source_type="google_drive",
        )
    )
    await service.ingest_documents(
        chunk_documents(
            [Document(page_content="local second", metadata={"source": "notes.md"})],
            source_type="local",
        )
    )

    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(ChunkRecord)
                    .where(ChunkRecord.file_path == "notes.md")
                    .order_by(ChunkRecord.source_type)
                )
            )
            .scalars()
            .all()
        )

    assert [(row.source_type, row.content) for row in rows] == [
        ("google_drive", "drive copy"),
        ("local", "local second"),
    ]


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


@pytest.mark.asyncio
async def test_ingest_folder_empty_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ingesting an empty folder should return early with zero counts."""
    import app.services.ingestion as ingestion_module
    from app.services.ingestion import IngestService

    def fail_if_called() -> FakeEmbeddings:
        raise AssertionError("empty folder should not initialize embeddings")

    monkeypatch.setattr(ingestion_module, "get_embeddings", fail_if_called)

    result = await IngestService().ingest_folder(tmp_path)

    assert result == {
        "status": "ok",
        "documents": 0,
        "chunks": 0,
        "files": [],
        "present": [],
    }
