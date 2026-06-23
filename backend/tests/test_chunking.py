"""Tests for document chunking via RecursiveCharacterTextSplitter.

CHUNK_SIZE is measured in characters (LangChain's default `len` function);
we treat that as a token-as-character proxy for Phase 1.
"""

import pytest
from langchain_core.documents import Document


def test_chunk_max_tokens() -> None:
    """No chunk exceeds CHUNK_SIZE characters."""
    from app.core.config import settings
    from app.services.ingestion import chunk_documents

    long_text = ("The quick brown fox jumps over the lazy dog. " * 100).strip()
    doc = Document(page_content=long_text, metadata={"source": "long.md"})

    chunks = chunk_documents([doc])

    assert len(chunks) > 1
    for c in chunks:
        assert len(c.page_content) <= settings.chunk_size, (
            f"chunk of {len(c.page_content)} chars exceeds limit {settings.chunk_size}"
        )


def test_chunk_overlap() -> None:
    """Adjacent chunks share approximately CHUNK_OVERLAP characters."""
    from app.core.config import settings
    from app.services.ingestion import chunk_documents

    long_text = (
        "alpha beta gamma delta epsilon zeta eta theta iota kappa " * 50
    ).strip()
    doc = Document(page_content=long_text, metadata={"source": "long.md"})

    chunks = chunk_documents([doc])

    assert len(chunks) >= 2

    # The tail of chunk N should reappear at the head of chunk N+1.
    overlap = settings.chunk_overlap
    tail = chunks[0].page_content[-overlap:]
    next_head_window = chunks[1].page_content[: overlap * 2]

    longest_shared = 0
    for length in range(10, len(tail) + 1):
        if tail[-length:] in next_head_window:
            longest_shared = length
    assert longest_shared >= overlap // 2, (
        f"adjacent chunks should share ~{overlap} chars; only {longest_shared} found"
    )


def test_heading_preserved_in_chunk() -> None:
    """H1/H2 headings remain in their chunk after splitting."""
    from app.services.ingestion import chunk_documents

    text = (
        "# Main Heading\n\n"
        + ("Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 20)
        + "\n\n## Sub Heading\n\n"
        + ("More body text follows here. " * 20)
    )
    doc = Document(page_content=text, metadata={"source": "headings.md"})

    chunks = chunk_documents([doc])

    joined = "\n".join(c.page_content for c in chunks)
    assert "# Main Heading" in joined
    assert "## Sub Heading" in joined


def test_empty_doc_returns_no_chunks() -> None:
    """Chunking an empty document yields zero chunks."""
    from app.services.ingestion import chunk_documents

    doc = Document(page_content="", metadata={"source": "empty.md"})

    chunks = chunk_documents([doc])

    assert chunks == []


def test_nul_bytes_removed_before_database_insert() -> None:
    """Postgres text columns reject NUL bytes emitted by some PDF extractors."""
    from app.services.ingestion import chunk_documents

    doc = Document(
        page_content="safe prefix\x00unsafe separator\x00safe suffix",
        metadata={"source": "nul-byte.pdf"},
    )

    chunks = chunk_documents([doc])

    assert chunks
    assert all("\x00" not in chunk.page_content for chunk in chunks)


def test_chunk_settings_defaults_match_documented_env_values() -> None:
    """Runtime defaults should match README/docs/.env.example quickstart values."""
    from app.core.config import Settings

    settings = Settings(_env_file=None)

    assert settings.chunk_size == 400
    assert settings.chunk_overlap == 50


def test_google_drive_token_default_uses_persisted_workspace() -> None:
    """Drive OAuth tokens should survive Docker container recreation by default."""
    from app.core.config import Settings

    settings = Settings(_env_file=None)

    assert settings.google_drive_token_path == "/workspace/.google-drive-token.json"


def test_settings_exposes_configurable_cors_origins() -> None:
    """CORS origins should be configurable without editing FastAPI wiring."""
    from app.core.config import Settings

    settings = Settings(
        cors_origins=["http://localhost:3000", "https://copilot.example.com"],
        _env_file=None,
    )

    assert settings.cors_origins == [
        "http://localhost:3000",
        "https://copilot.example.com",
    ]


def test_settings_loads_cors_origins_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CORS_ORIGINS should accept a JSON list from env/.env settings."""
    from app.core.config import Settings

    monkeypatch.setenv(
        "CORS_ORIGINS",
        '["http://localhost:3000","https://copilot.example.com"]',
    )

    settings = Settings(_env_file=None)

    assert settings.cors_origins == [
        "http://localhost:3000",
        "https://copilot.example.com",
    ]


def test_chunk_overlap_must_be_smaller_than_chunk_size() -> None:
    """Invalid user settings should fail before LangChain splitter construction."""
    from app.services.ingestion import chunk_documents

    doc = Document(page_content="small note", metadata={"source": "notes.md"})

    try:
        chunk_documents([doc], chunk_size=100, chunk_overlap=100)
    except ValueError as exc:
        assert "chunk_overlap must be smaller than chunk_size" in str(exc)
    else:
        raise AssertionError("expected invalid chunk settings to raise ValueError")


def test_settings_reject_invalid_chunk_overlap() -> None:
    """Bad env settings should fail during config loading, before runtime ingest."""
    from pydantic import ValidationError

    from app.core.config import Settings

    try:
        Settings(chunk_size=100, chunk_overlap=100, _env_file=None)
    except ValidationError as exc:
        assert "chunk_overlap must be smaller than chunk_size" in str(exc)
    else:
        raise AssertionError("expected invalid settings to raise ValidationError")


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("chunk_size", 0),
        ("chunk_overlap", -1),
        ("max_upload_file_mb", 0),
        ("retrieval_min_score", 1.01),
        ("retrieval_min_score", -1.01),
    ],
)
def test_settings_reject_defensively_invalid_values(
    field_name: str, value: int | float
) -> None:
    """Settings constraints should reject values that would break downstream code."""
    from pydantic import ValidationError

    from app.core.config import Settings

    try:
        Settings(**{field_name: value}, _env_file=None)
    except ValidationError:
        return
    raise AssertionError(f"expected invalid {field_name}={value!r} to raise")
