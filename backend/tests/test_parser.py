"""Tests for document parsing via LocalFolderConnector.

Covers Markdown + PDF extraction, hidden-folder skipping, and metadata
preservation. Text and PDF loading are hand-rolled on the stdlib and
``pypdf`` (#18: ``langchain-community`` is sunset upstream).
"""

import inspect
import re
from pathlib import Path
from typing import get_type_hints

import pytest


def _load_all(connector) -> list:
    """Every document the connector loads, in walk order (what ingest reads)."""
    return [
        doc
        for path in connector.iter_supported_files()
        for doc in connector.load_file(path)
    ]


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
        d for d in _load_all(connector) if d.metadata["source"].endswith(".md")
    ]

    assert len(md_docs) == 1
    assert isinstance(md_docs[0].page_content, str)
    assert "body of the markdown note" in md_docs[0].page_content


def test_pdf_loads_as_string(vault: Path) -> None:
    from app.connectors.local_folder import LocalFolderConnector

    connector = LocalFolderConnector(root_path=vault)
    pdf_docs = [
        d for d in _load_all(connector) if d.metadata["source"].endswith(".pdf")
    ]

    assert len(pdf_docs) >= 1
    combined = "".join(d.page_content for d in pdf_docs)
    assert isinstance(combined, str)
    assert "Hello PDF World" in combined


def test_obsidian_hidden_folders_skipped(vault: Path) -> None:
    from app.connectors.local_folder import LocalFolderConnector

    connector = LocalFolderConnector(root_path=vault)
    sources = [d.metadata["source"] for d in _load_all(connector)]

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
    sources = [doc.metadata["source"] for doc in _load_all(connector)]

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
        d for d in _load_all(connector) if d.metadata["source"].endswith(".md")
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

    from app.connectors.local_folder import (
        DocxLoader,
        PdfLoader,
        PptxLoader,
        TextLoader,
    )

    assert hints["return"] == TextLoader | PdfLoader | DocxLoader | PptxLoader | None


def test_txt_files_load_with_relative_source(tmp_path: Path) -> None:
    """Plain .txt files are first-class documents."""
    from app.connectors.local_folder import LocalFolderConnector

    (tmp_path / "journal").mkdir()
    (tmp_path / "journal" / "day1.txt").write_text(
        "Started hybrid retrieval today.", encoding="utf-8"
    )

    docs = _load_all(LocalFolderConnector(root_path=tmp_path))

    assert len(docs) == 1
    assert "hybrid retrieval" in docs[0].page_content
    assert docs[0].metadata["source"] == "journal/day1.txt"


def test_docx_files_load_paragraphs_and_tables(tmp_path: Path) -> None:
    """Word documents load paragraph and table text."""
    import docx

    from app.connectors.local_folder import LocalFolderConnector

    document = docx.Document()
    document.add_paragraph("Quarterly review for project ZEPHYR9.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Budget"
    table.cell(0, 1).text = "Approved"
    document.save(str(tmp_path / "review.docx"))

    docs = _load_all(LocalFolderConnector(root_path=tmp_path))

    assert len(docs) == 1
    assert "ZEPHYR9" in docs[0].page_content
    assert "Budget" in docs[0].page_content
    assert "Approved" in docs[0].page_content
    assert docs[0].metadata["source"] == "review.docx"


def test_pptx_files_load_one_document_per_slide(tmp_path: Path) -> None:
    """PowerPoint decks load slide-by-slide so citations carry slide numbers."""
    from pptx import Presentation
    from pptx.util import Inches

    from app.connectors.local_folder import LocalFolderConnector

    prs = Presentation()
    for slide_text in ("Roadmap overview", "Phase three retrieval quality"):
        slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank layout
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
        box.text_frame.text = slide_text
    prs.save(str(tmp_path / "deck.pptx"))

    docs = _load_all(LocalFolderConnector(root_path=tmp_path))

    assert len(docs) == 2
    assert "Roadmap overview" in docs[0].page_content
    assert "retrieval quality" in docs[1].page_content
    # 0-indexed like PyPDFLoader's `page`; ingestion converts to 1-indexed.
    assert docs[0].metadata["page"] == 0
    assert docs[1].metadata["page"] == 1
    assert docs[0].metadata["source"] == "deck.pptx"


def test_supported_suffixes_is_the_single_source_of_truth() -> None:
    """Watcher and upload endpoint must share the connector's suffix set."""
    from app.api import ingest as ingest_api
    from app.connectors.local_folder import SUPPORTED_SUFFIXES
    from app.services import watcher as watcher_service

    assert {".md", ".pdf", ".txt", ".docx", ".pptx"} <= SUPPORTED_SUFFIXES
    assert watcher_service.SUPPORTED_SUFFIXES is SUPPORTED_SUFFIXES
    assert ingest_api.SUPPORTED_UPLOAD_SUFFIXES is SUPPORTED_SUFFIXES


def test_pdf_loader_emits_zero_indexed_page_per_page(tmp_path: Path) -> None:
    """PdfLoader keeps PyPDFLoader's contract: one Document per page, ``page``
    0-indexed (ingestion adds 1 for citations), ``source`` = the file path."""
    from app.connectors.local_folder import PdfLoader

    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(_build_minimal_pdf("Quarterly numbers"))

    docs = PdfLoader(str(pdf)).load()

    assert len(docs) == 1
    assert docs[0].metadata == {"source": str(pdf), "page": 0}
    assert "Quarterly numbers" in docs[0].page_content


def test_text_loader_reads_utf8(tmp_path: Path) -> None:
    """TextLoader decodes UTF-8 (non-ASCII notes must survive ingestion)."""
    from app.connectors.local_folder import TextLoader

    note = tmp_path / "café.md"
    note.write_text("Résumé — naïve façade ✓", encoding="utf-8")

    (doc,) = TextLoader(str(note)).load()

    assert doc.page_content == "Résumé — naïve façade ✓"
    assert doc.metadata == {"source": str(note)}


def test_app_no_longer_imports_langchain_community() -> None:
    """``langchain-community`` is sunset upstream (repo archived Jun 2026)."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    offenders = [
        str(path.relative_to(app_dir))
        for path in app_dir.rglob("*.py")
        if re.search(
            r"^\s*(?:from|import)\s+langchain_community\b",
            path.read_text(),
            re.MULTILINE,
        )
    ]
    assert offenders == []
