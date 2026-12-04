"""Contextual retrieval wired into ingest, retrieval and the summary (#169).

Postgres only (``require_db``); embeddings and the situating model are fakes.
Pins the contract the issue sets:

* off by default, and off means no model call and no ``context``;
* on, every chunk of a multi-chunk raw file stores its line in
  ``chunks.context`` and is embedded as ``line + chunk``, while ``content``
  (what citations show and the answer model reads) stays the original text;
  a one-chunk file is its own context and gets no line and no call;
* the line feeds the full-text leg too;
* a model failure leaves that document with plain chunks, never a failed
  ingest;
* wiki rows are never contextualised;
* ``GET /knowledge/summary`` says whether the flag is on and how many files
  were indexed with context, so a mixed index is visible.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

import app.services.chunk_context as chunk_context_module
import app.services.ingestion as ingestion_module
import app.services.retrieval as retrieval_module
from app.core.config import Settings, settings
from app.models.chunk import ChunkRecord

ALPHA = (
    "# Alpha\n\n"
    + "The goal is 110 kg by March, three sessions a week. " * 6
    + "\n\n## Squats\n\n"
    + "Squats on Monday and Thursday, five sets of five. " * 6
)


class RecordingEmbeddings:
    """Fixed vectors; records every text it was asked to embed."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.texts.extend(texts)
        return [[0.01] * 768 for _ in texts]


class FakeSituator:
    """Answers with one line per passage, naming the file; counts calls."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def generate(self, system: str, user: str) -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError("model unavailable")
        passages = user.count("<passage n=")
        return json.dumps({"contexts": ["Situated zephyrline note."] * passages})


@pytest.fixture
async def setup(require_db, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Empty chunks table, fake embeddings, a two-file folder."""
    from conftest import reset_chunks_table

    from app.core.database import init_db

    await init_db()
    await reset_chunks_table()
    embeddings = RecordingEmbeddings()
    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: embeddings)
    (tmp_path / "a.md").write_text(ALPHA, "utf-8")  # several chunks
    (tmp_path / "b.md").write_text("Plain second file.", "utf-8")  # one chunk
    return embeddings, tmp_path


def _use_situator(monkeypatch: pytest.MonkeyPatch, situator: FakeSituator) -> None:
    monkeypatch.setattr(settings, "contextual_retrieval_enabled", True)
    monkeypatch.setattr(chunk_context_module, "get_context_llm", lambda: situator)


async def _rows() -> list[ChunkRecord]:
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ChunkRecord).order_by(ChunkRecord.file_path)
        )
        return list(result.scalars())


def test_flag_is_off_by_default() -> None:
    assert Settings().contextual_retrieval_enabled is False


async def test_off_means_no_model_call_and_no_context(setup, monkeypatch) -> None:
    embeddings, folder = setup
    situator = FakeSituator()
    monkeypatch.setattr(chunk_context_module, "get_context_llm", lambda: situator)

    await ingestion_module.IngestService().ingest_folder(folder)

    assert situator.calls == 0
    assert {row.context for row in await _rows()} == {None}
    assert not any("Situated" in text for text in embeddings.texts)


async def test_on_stores_the_line_embeds_it_and_keeps_content(
    setup, monkeypatch
) -> None:
    embeddings, folder = setup
    situator = FakeSituator()
    _use_situator(monkeypatch, situator)

    result = await ingestion_module.IngestService().ingest_folder(folder)

    assert result["status"] == "ok"
    assert situator.calls == 1  # one per multi-chunk document; b.md needs none
    rows = await _rows()
    alpha = [row for row in rows if row.file_path == "a.md"]
    (beta,) = [row for row in rows if row.file_path == "b.md"]
    assert len(alpha) > 1
    assert {row.context for row in alpha} == {"Situated zephyrline note."}
    assert beta.context is None
    assert alpha[0].content.startswith("# Alpha")
    assert not any("Situated" in row.content for row in rows)
    assert sorted(embeddings.texts) == sorted(
        [f"Situated zephyrline note.\n\n{row.content}" for row in alpha]
        + [beta.content]
    )


async def test_model_failure_keeps_plain_chunks_and_a_successful_ingest(
    setup, monkeypatch
) -> None:
    embeddings, folder = setup
    _use_situator(monkeypatch, FakeSituator(fail=True))

    result = await ingestion_module.IngestService().ingest_folder(folder)

    assert result["status"] == "ok"
    assert result["documents"] == 2
    assert {row.context for row in await _rows()} == {None}
    assert all("Situated" not in text for text in embeddings.texts)


async def test_wiki_rows_are_never_contextualised(setup, monkeypatch) -> None:
    from langchain_core.documents import Document

    _, _ = setup
    situator = FakeSituator()
    _use_situator(monkeypatch, situator)
    chunk = Document(
        page_content="Wiki page text.",
        metadata={
            "file_path": "wiki/a.md",
            "page_number": 1,
            "chunk_index": 0,
            "source_type": "wiki",
            "namespace": "wiki",
            "file_hash": "h",
            "indexed_at": datetime.now(timezone.utc),
        },
    )

    await ingestion_module.IngestService().ingest_documents([chunk], namespace="wiki")

    assert situator.calls == 0
    assert [row.context for row in await _rows()] == [None]


async def test_prepared_raw_chunks_are_contextualised_too(setup, monkeypatch) -> None:
    """Connector-chunked raw files (Google Drive) take the same path."""
    from langchain_core.documents import Document

    _, _ = setup
    situator = FakeSituator()
    _use_situator(monkeypatch, situator)
    chunks = [
        Document(
            page_content=f"Drive passage {index}.",
            metadata={
                "file_path": "drive/doc.md",
                "page_number": 1,
                "chunk_index": index,
                "source_type": "google_drive",
                "namespace": "raw",
                "file_hash": "h",
                "indexed_at": datetime.now(timezone.utc),
            },
        )
        for index in range(2)
    ]

    await ingestion_module.IngestService().ingest_documents(chunks, namespace="raw")

    assert situator.calls == 1
    assert {row.context for row in await _rows()} == {"Situated zephyrline note."}


async def test_keyword_leg_matches_words_that_are_only_in_the_line(
    setup, monkeypatch
) -> None:
    """The line is part of the full-text input, not only of the embedding."""
    _, folder = setup
    _use_situator(monkeypatch, FakeSituator())
    await ingestion_module.IngestService().ingest_folder(folder)

    class FarQuery:
        async def aembed_query(self, question: str) -> list[float]:
            vec = [0.0] * 768
            vec[5] = 1.0  # orthogonal-ish: the dense leg finds nothing
            return vec

    monkeypatch.setattr(retrieval_module, "_get_embeddings_for_running_loop", FarQuery)
    monkeypatch.setattr(settings, "hybrid_search_enabled", True)

    docs = await retrieval_module.RetrievalService().retrieve("zephyrline", top_k=5)

    assert {doc.metadata["file_path"] for doc in docs} == {"a.md"}
    assert all("zephyrline" not in doc.page_content for doc in docs)


async def test_summary_reports_mode_and_files_with_context(setup, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    _, folder = setup
    situator = FakeSituator()
    _use_situator(monkeypatch, situator)
    await ingestion_module.IngestService().ingest_local_path(folder, folder / "a.md")
    monkeypatch.setattr(settings, "contextual_retrieval_enabled", False)
    await ingestion_module.IngestService().ingest_local_path(folder, folder / "b.md")

    body = TestClient(app).get("/knowledge/summary").json()

    assert body["files"] == 2
    assert body["contextual_retrieval"] == {"enabled": False, "files_with_context": 1}
