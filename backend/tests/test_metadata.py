"""Tests for chunk metadata enrichment by the ingestion pipeline.

Each chunk emitted by `chunk_documents` must carry the metadata fields
needed by the persistence layer: file_path, page_number, indexed_at,
chunk_index, source_type.
"""

from datetime import datetime

import pytest
from langchain_core.documents import Document


@pytest.fixture
def chunks() -> list[Document]:
    from app.services.ingestion import chunk_documents

    text = (
        "# Bio\n\nI am a software engineer in Wellington. " * 10
        + "I build local-first AI assistants. " * 10
    )
    raw = Document(
        page_content=text,
        metadata={"source": "about-me/bio.md", "page": 1},
    )
    return chunk_documents([raw], source_type="local")


def test_chunk_has_file_path(chunks: list[Document]) -> None:
    assert chunks, "expected at least one chunk"
    for c in chunks:
        assert "file_path" in c.metadata
        assert c.metadata["file_path"] == "about-me/bio.md"


def test_chunk_has_page_number(chunks: list[Document]) -> None:
    assert chunks
    for c in chunks:
        assert "page_number" in c.metadata
        assert isinstance(c.metadata["page_number"], int)
        assert c.metadata["page_number"] >= 1


def test_chunk_has_timestamp(chunks: list[Document]) -> None:
    """Each chunk has an indexed_at timestamp."""
    assert chunks
    for c in chunks:
        assert "indexed_at" in c.metadata
        ts = c.metadata["indexed_at"]
        if isinstance(ts, str):
            datetime.fromisoformat(ts)  # raises if not ISO-8601
        else:
            assert isinstance(ts, datetime)


def test_chunk_has_chunk_index(chunks: list[Document]) -> None:
    """chunk_index is a sequential int starting from 0 within a file."""
    assert len(chunks) >= 2
    indices = [c.metadata["chunk_index"] for c in chunks]
    assert indices == list(range(len(chunks)))


def test_chunk_has_source_type(chunks: list[Document]) -> None:
    assert chunks
    for c in chunks:
        assert "source_type" in c.metadata
        assert c.metadata["source_type"] in {"local", "drive", "slack"}


def test_chunk_defaults_to_raw_namespace(chunks: list[Document]) -> None:
    """Raw ingestion chunks are tagged with namespace='raw'."""
    assert chunks
    for c in chunks:
        assert c.metadata["namespace"] == "raw"


def test_chunk_has_stable_file_hash(chunks: list[Document]) -> None:
    """Every chunk from a file carries the same SHA-256 file_hash."""
    assert chunks
    hashes = {c.metadata["file_hash"] for c in chunks}

    assert len(hashes) == 1
    file_hash = hashes.pop()
    assert isinstance(file_hash, str)
    assert len(file_hash) == 64
    assert all(ch in "0123456789abcdef" for ch in file_hash)
