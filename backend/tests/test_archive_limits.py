"""Zip-bomb guard for the .docx / .pptx loaders (#258).

Both formats are zip archives, and python-docx / python-pptx read every part
fully into memory before lxml parses it. Measured before the fix: a 1 MiB
.docx whose document.xml inflates to 1 GiB of whitespace drove the process to
about 3 GiB peak RSS before lxml refused the oversized text node, so a file
under the 10 MB upload cap could exhaust the machine.

The loaders now read the archive's directory first and refuse a file that
would inflate by more than ``MAX_UPLOAD_FILE_MB`` beyond its size on disk.
Entries stored without compression (images are usually already compressed)
add nothing, so a photo-heavy deck is not refused for its photos.

The fixtures are generated at test time with a small limit (1 MB), so no
large file is committed and none is written.
"""

import io
import zipfile
from pathlib import Path

import docx
import pytest
from pptx import Presentation

from app.connectors import local_folder
from app.connectors.local_folder import ArchiveTooLargeError, LocalFolderConnector
from app.core.config import settings

MIB = 1024 * 1024

# Main text part of each format: the part a bomb would inflate.
MAIN_PART = {".docx": "word/document.xml", ".pptx": "ppt/slides/slide1.xml"}


def _base_archive(suffix: str) -> bytes:
    """A small valid document of the given type, as bytes."""
    buffer = io.BytesIO()
    if suffix == ".docx":
        document = docx.Document()
        document.add_paragraph("hello")
        document.save(buffer)
    else:
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = "hello"
        deck.save(buffer)
    return buffer.getvalue()


def _write_archive(path: Path, inflate_mib: int, stored_mib: int = 0) -> None:
    """Rewrite a valid document so its main part carries ``inflate_mib`` MiB
    of deflated whitespace (valid XML, compresses ~1000:1), optionally with
    an extra ``stored_mib`` MiB entry kept uncompressed, like an image."""
    source = zipfile.ZipFile(io.BytesIO(_base_archive(path.suffix)))
    target = MAIN_PART[path.suffix]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == target and inflate_mib:
                head, declaration_end, tail = data.partition(b"?>")
                data = head + declaration_end + b" " * (inflate_mib * MIB) + tail
            archive.writestr(info.filename, data)
        if stored_mib:
            archive.writestr(
                zipfile.ZipInfo("media/photo.bin"),
                bytes(stored_mib * MIB),
                compress_type=zipfile.ZIP_STORED,
            )


@pytest.fixture
def one_mb_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink the limit so a fixture that proves the point stays small."""
    monkeypatch.setattr(settings, "max_upload_file_mb", 1)


@pytest.mark.parametrize("suffix", [".docx", ".pptx"])
def test_bomb_is_refused_before_it_is_inflated(
    tmp_path: Path,
    one_mb_limit: None,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    """The loader refuses the file from its zip directory alone; the parser
    that would inflate every part is never called."""
    path = tmp_path / f"bomb{suffix}"
    _write_archive(path, inflate_mib=4)
    assert path.stat().st_size < MIB / 10  # small on disk: that is the point

    def _must_not_parse(*_: object) -> None:
        raise AssertionError("the archive was opened for parsing")

    monkeypatch.setattr(docx, "Document", _must_not_parse)
    monkeypatch.setattr(local_folder, "_open_presentation", _must_not_parse)

    with pytest.raises(ArchiveTooLargeError) as raised:
        LocalFolderConnector(tmp_path).load_file(path)

    assert "MAX_UPLOAD_FILE_MB" in str(raised.value)
    assert path.name in str(raised.value)


@pytest.mark.parametrize("suffix", [".docx", ".pptx"])
def test_document_within_the_limit_still_loads(
    tmp_path: Path, one_mb_limit: None, suffix: str
) -> None:
    """Text that inflates by less than the limit is read as before."""
    path = tmp_path / f"fine{suffix}"
    _write_archive(path, inflate_mib=0)

    documents = LocalFolderConnector(tmp_path).load_file(path)

    assert "hello" in "\n".join(doc.page_content for doc in documents)


@pytest.mark.parametrize("suffix", [".docx", ".pptx"])
def test_stored_entries_do_not_count_against_the_limit(
    tmp_path: Path, one_mb_limit: None, suffix: str
) -> None:
    """A 3 MiB uncompressed entry (an image, say) takes 3 MiB on disk too:
    it does not inflate, so the 1 MB limit does not refuse the file."""
    path = tmp_path / f"photos{suffix}"
    _write_archive(path, inflate_mib=0, stored_mib=3)

    documents = LocalFolderConnector(tmp_path).load_file(path)

    assert "hello" in "\n".join(doc.page_content for doc in documents)


def test_archive_too_large_is_a_value_error() -> None:
    """Callers that catch ``ValueError`` for bad input also catch this one."""
    assert issubclass(ArchiveTooLargeError, ValueError)
