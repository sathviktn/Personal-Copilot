"""Tests for document parsing via LocalFolderConnector.

Covers Markdown + PDF extraction, hidden-folder skipping, and metadata
preservation. The connector is built on LangChain's TextLoader and
PyPDFLoader under the hood.
"""

import inspect
from pathlib import Path
from typing import get_type_hints

import pytest
from langchain_community.document_loaders import PyPDFLoader, TextLoader


def _build_minimal_pdf(text: str) -> bytes:
    """Build a tiny valid single-page PDF containing the given text.

    Hand-rolled to avoid adding a PDF-writing dependency just for tests.
    Verified against pypdf's text extraction.
    """
    content_stream = f"BT /F1 24 Tf 100 700 Td ({text}) Tj ET".encode()
    obj4 = (
        b"<</Length "
        + str(len(content_stream)).encode()
        + b">>\nstream\n"
        + content_stream
        + b"\nendstream"
    )
    objects = [
        b"<</Type /Catalog /Pages 2 0 R>>",
        b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources <</Font <</F1 5 0 R>>>>>>",
        obj4,
        b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<</Size {len(objects) + 1} /Root 1 0 R>>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    return bytes(out)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Temporary document vault with a Markdown file, a PDF, and a hidden folder."""
    (tmp_path / "notes.md").write_text(
        "# Notes\n\nThis is the body of the markdown note.\n"
    )
    (tmp_path / "report.pdf").write_bytes(_build_minimal_pdf("Hello PDF World"))

    obsidian = tmp_path / ".obsidian"
    obsidian.mkdir()
    (obsidian / "workspace.md").write_text("internal obsidian state")

    return tmp_path


def test_markdown_loads_as_string(vault: Path) -> None:
    from app.connectors.local_folder import LocalFolderConnector

    connector = LocalFolderConnector(root_path=vault)
    md_docs = [
        d for d in connector.list_documents() if d.metadata["source"].endswith(".md")
    ]

    assert len(md_docs) == 1
    assert isinstance(md_docs[0].page_content, str)
    assert "body of the markdown note" in md_docs[0].page_content


def test_pdf_loads_as_string(vault: Path) -> None:
    from app.connectors.local_folder import LocalFolderConnector

    connector = LocalFolderConnector(root_path=vault)
    pdf_docs = [
        d for d in connector.list_documents() if d.metadata["source"].endswith(".pdf")
    ]

    assert len(pdf_docs) >= 1
    combined = "".join(d.page_content for d in pdf_docs)
    assert isinstance(combined, str)
    assert "Hello PDF World" in combined


def test_obsidian_hidden_folders_skipped(vault: Path) -> None:
    from app.connectors.local_folder import LocalFolderConnector

    connector = LocalFolderConnector(root_path=vault)
    sources = [d.metadata["source"] for d in connector.list_documents()]

    assert sources, "expected at least one document to be discovered"
    assert not any(".obsidian" in s for s in sources), (
        f"hidden .obsidian folder should be skipped, got: {sources}"
    )


def test_hidden_files_are_skipped(tmp_path: Path) -> None:
    """Dotfiles should not be loaded even when they have a supported suffix."""
    from app.connectors.local_folder import LocalFolderConnector

    (tmp_path / ".secret.md").write_text("hidden", encoding="utf-8")
    (tmp_path / "visible.md").write_text("visible", encoding="utf-8")

    connector = LocalFolderConnector(root_path=tmp_path)
    sources = [doc.metadata["source"] for doc in connector.list_documents()]

    assert sources == ["visible.md"]


def test_iter_supported_files_filters_unsupported_files(tmp_path: Path) -> None:
    """Only files with a configured loader should reach ingestion."""
    from app.connectors.local_folder import LocalFolderConnector

    (tmp_path / "notes.md").write_text("notes", encoding="utf-8")
    (tmp_path / "archive.zip").write_text("zip", encoding="utf-8")

    connector = LocalFolderConnector(root_path=tmp_path)
    supported = [path.name for path in connector.iter_supported_files()]

    assert supported == ["notes.md"]


def test_load_file_returns_empty_for_unsupported_file(tmp_path: Path) -> None:
    """Unsupported files should be ignored by host-path ingestion."""
    from app.connectors.local_folder import LocalFolderConnector

    unsupported = tmp_path / "archive.zip"
    unsupported.write_text("zip", encoding="utf-8")
    connector = LocalFolderConnector(root_path=tmp_path)

    assert connector.load_file(unsupported) == []


def test_load_file_returns_empty_for_out_of_root_path(tmp_path: Path) -> None:
    """Public file loading should reject supported files outside the vault root."""
    from app.connectors.local_folder import LocalFolderConnector

    vault = tmp_path / "vault"
    outside = tmp_path / "outside.md"
    vault.mkdir()
    outside.write_text("# Outside\n\nNot part of this vault.", encoding="utf-8")
    connector = LocalFolderConnector(root_path=vault)

    assert connector.load_file(outside) == []


def test_file_metadata_preserved(vault: Path) -> None:
    from app.connectors.local_folder import LocalFolderConnector

    connector = LocalFolderConnector(root_path=vault)
    md_docs = [
        d for d in connector.list_documents() if d.metadata["source"].endswith(".md")
    ]

    assert len(md_docs) == 1
    assert md_docs[0].metadata["source"] == "notes.md"


def test_connector_uses_posix_metadata_paths() -> None:
    """Connector metadata paths must be slash-stable across platforms."""
    from app.connectors.local_folder import LocalFolderConnector

    source = inspect.getsource(LocalFolderConnector.load_file)

    assert ".as_posix()" in source


def test_missing_root_folder_fails_fast(tmp_path: Path) -> None:
    """A typo in the ingest folder path should not look like a valid empty ingest."""
    from app.connectors.local_folder import LocalFolderConnector

    with pytest.raises(FileNotFoundError):
        LocalFolderConnector(root_path=tmp_path / "missing")


def test_file_root_path_fails_fast(tmp_path: Path) -> None:
    """The local connector only accepts directories as ingest roots."""
    from app.connectors.local_folder import LocalFolderConnector

    file_path = tmp_path / "notes.md"
    file_path.write_text("# Notes\n")

    with pytest.raises(NotADirectoryError):
        LocalFolderConnector(root_path=file_path)


def test_loader_for_return_type_is_documented() -> None:
    """The private loader factory still follows the repo-wide type-hint rule."""
    from app.connectors.local_folder import LocalFolderConnector

    hints = get_type_hints(LocalFolderConnector._loader_for)

    assert hints["return"] == TextLoader | PyPDFLoader | None
