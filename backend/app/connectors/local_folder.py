"""Local-folder source connector.

A connector's job is to enumerate documents from one source (a local
folder, a Google Drive root, a Slack channel, …) and yield them as
LangChain ``Document`` objects. The ingestion service is connector-
agnostic — it sees a stream of ``Document`` instances and doesn't care
where they came from.

Phase 2 keeps :class:`LocalFolderConnector` as the filesystem-backed
connector alongside the Google Drive connector. The two sources share
the same downstream chunking, embedding, and pgvector persistence path.
"""

import os
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from langchain_core.documents import Document

from app.core.config import settings

# The single source of truth for ingestable file types. The watcher and
# the browser-upload endpoint import THIS set — never redefine it there.
SUPPORTED_SUFFIXES = frozenset({".md", ".txt", ".pdf", ".docx", ".pptx"})


def raise_walk_error(error: OSError) -> None:
    """``os.walk`` error hook that fails the walk instead of skipping a folder.

    Shared with the watcher: anything that treats "not found by the walk"
    as "deleted" must not mistake an unreadable folder for an empty one.
    """
    raise error


class ArchiveTooLargeError(ValueError):
    """A .docx / .pptx would inflate past the configured limit (#258)."""


def check_archive_expansion(path: str) -> None:
    """Refuse a zip-based document that would unzip into too much memory.

    .docx and .pptx are zip archives, and python-docx / python-pptx read
    every part fully into memory before parsing it: a 1 MiB file whose XML
    inflates to 1 GiB measured ~3 GiB peak RSS (#258). The check reads only
    the zip directory. Each entry's declared size is a true upper bound,
    because ``zipfile`` stops at that size and a longer stream fails its
    CRC check, so an archive cannot lie its way past it.

    The limit is on growth: what the entries add once unzipped beyond what
    they take on disk, at most ``MAX_UPLOAD_FILE_MB``. Entries stored
    without compression (images usually are) add nothing, so a deck full
    of photos is not refused for its photos.

    Args:
        path: Path to the archive.

    Raises:
        ArchiveTooLargeError: The growth exceeds the limit.
        zipfile.BadZipFile: The file is not a zip archive.
    """
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
    growth = sum(entry.file_size - entry.compress_size for entry in entries)
    limit = settings.max_upload_file_mb * 1024 * 1024
    if growth > limit:
        raise ArchiveTooLargeError(
            f"{Path(path).name} would unzip to {growth // (1024 * 1024)} MB more "
            f"than its size on disk; the limit is MAX_UPLOAD_FILE_MB "
            f"({settings.max_upload_file_mb} MB)"
        )


def _open_presentation(path: str) -> Any:
    """Parse a .pptx with python-pptx (imported lazily: it is heavy)."""
    from pptx import Presentation

    return Presentation(path)


class TextLoader:
    """Markdown / plain-text loader: the whole file as one UTF-8 Document.

    Replaces ``langchain_community``'s TextLoader (#18: that package is
    sunset upstream); reading a file needs no dependency.
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> list[Document]:
        """Return one Document with the file's decoded text."""
        text = Path(self.path).read_text(encoding="utf-8")
        return [Document(page_content=text, metadata={"source": self.path})]


class PdfLoader:
    """PDF loader on ``pypdf``: one Document per page.

    Keeps the contract ``langchain_community``'s PyPDFLoader established and
    ingestion relies on: ``metadata["page"]`` is the 0-indexed page number
    (converted to 1-indexed ``page_number`` for citations), ``source`` is
    the path. Empty pages are kept so page numbering never shifts.
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> list[Document]:
        """Return one Document per page with its extracted text."""
        from pypdf import PdfReader

        reader = PdfReader(self.path)
        return [
            Document(
                page_content=page.extract_text() or "",
                metadata={"source": self.path, "page": index},
            )
            for index, page in enumerate(reader.pages)
        ]


class DocxLoader:
    """Word (.docx) loader: paragraph text plus table cell text.

    Hand-rolled on ``python-docx`` instead of LangChain's Docx2txt/
    Unstructured loaders to avoid their heavyweight dependency trees —
    the whole job is "give me the text".
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> list[Document]:
        """Return one Document with all paragraph and table text."""
        import docx

        check_archive_expansion(self.path)  # before anything is inflated
        parsed = docx.Document(self.path)
        parts = [p.text for p in parsed.paragraphs if p.text.strip()]
        for table in parsed.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    # Tab-join keeps table rows readable as one line each.
                    parts.append("\t".join(cells))
        return [Document(page_content="\n".join(parts), metadata={"source": self.path})]


class PptxLoader:
    """PowerPoint (.pptx) loader: one Document per slide.

    Slides map onto the ``page`` metadata convention :class:`PdfLoader`
    uses (0-indexed; ingestion converts to 1-indexed), so slide
    numbers show up in citations exactly like PDF pages do.
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> list[Document]:
        """Return one Document per slide containing all shape text."""
        check_archive_expansion(self.path)  # before anything is inflated
        documents: list[Document] = []
        for index, slide in enumerate(_open_presentation(self.path).slides):
            texts: list[str] = []
            for shape in slide.shapes:
                text = getattr(shape, "text", "")
                if text and text.strip():
                    texts.append(text.strip())
            if not texts:
                continue  # skip image-only slides rather than storing blanks
            documents.append(
                Document(
                    page_content="\n".join(texts),
                    metadata={"source": self.path, "page": index},
                )
            )
        return documents


class LocalFolderConnector:
    """Recursively reads supported document files from a folder tree.

    Supported types are defined once in :data:`SUPPORTED_SUFFIXES`:
    Markdown, plain text, PDF, Word, and PowerPoint.

    Folders whose name starts with ``.`` (``.obsidian``, ``.trash``, etc.)
    are skipped at every level — these are tool-private directories
    that almost always contain noise rather than user content.

    The ``metadata["source"]`` on every yielded ``Document`` is rewritten
    to the path **relative to the vault root** (e.g. ``"about-me/bio.md"``)
    rather than the absolute path. Two reasons: (1) citations should be
    portable across machines, and (2) the ``file_path`` column on
    ``ChunkRecord`` is bounded at 1024 chars and absolute paths on macOS
    can blow through that on deep trees.
    """

    def __init__(self, root_path: Path) -> None:
        # ``resolve()`` makes the path absolute and follows symlinks once
        # at construction time, so subsequent ``relative_to`` calls are
        # well-defined regardless of how the caller passed the path.
        self.root_path = Path(root_path).resolve()
        if not self.root_path.exists():
            raise FileNotFoundError(f"Directory does not exist: {self.root_path}")
        if not self.root_path.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {self.root_path}")

    def relative_inside(self, file_path: Path | str) -> str | None:
        """Return the file's root-relative path, or ``None`` if it leads outside.

        The path is resolved first, so a symlink is judged by where it
        points: ``None`` means following it would read a file outside the
        root. Such a file is never read and never indexed (#259): the
        ingest allowlist (``core/path_policy.py``) checks the folder, and
        this keeps every file in it inside that folder too.

        Args:
            file_path: A path found under the root (absolute or root-relative).
        """
        resolved = (self.root_path / Path(file_path)).resolve()
        if not resolved.is_relative_to(self.root_path):
            return None
        return resolved.relative_to(self.root_path).as_posix()

    def display_name(self, file_path: Path | str) -> str:
        """Root-relative name of a path as found, without following links.

        Used to report a skipped link by the name the user sees in the
        folder, never by its target (which may be any host path).
        """
        path = Path(file_path)
        if path.is_absolute():
            if not path.is_relative_to(self.root_path):
                return path.name
            return path.relative_to(self.root_path).as_posix()
        return path.as_posix()

    def iter_supported_files(self, strict: bool = False) -> Iterable[Path]:
        """Yield files that have a loader, preserving the connector walk order.

        Args:
            strict: Raise ``OSError`` when any folder in the tree cannot be
                listed, instead of silently skipping it. A source sync uses
                this before forgetting files that are "no longer on disk"
                (#175): an unreadable or unmounted folder must not look
                like an empty one, or the sync would delete everything.
        """
        for file_path in self._iter_files(strict=strict):
            if self._loader_for(file_path) is not None:
                yield file_path

    def load_file(self, file_path: Path) -> list[Document]:
        """Load one supported file and stamp vault-relative metadata.

        Args:
            file_path: Absolute or root-relative path to a supported file.

        Returns:
            Loaded LangChain documents, with ``metadata["source"]`` set to
            the path relative to ``self.root_path``.
        """
        resolved = Path(file_path).resolve()
        loader = self._loader_for(resolved)
        if loader is None:
            return []
        if not resolved.is_relative_to(self.root_path):
            return []
        relative = resolved.relative_to(self.root_path).as_posix()
        documents = loader.load()
        for doc in documents:
            # Stamp the relative path so downstream code is filesystem-
            # independent. Loaders default ``source`` to the absolute
            # path; we overwrite it.
            doc.metadata["source"] = relative
        return documents

    def _iter_files(self, strict: bool = False) -> Iterable[Path]:
        """Walk ``self.root_path`` and yield files, skipping dot-folders.

        ``os.walk`` lets us prune hidden directories in-place before
        traversal descends into them. That matters for large vaults where
        tool folders like ``.git`` or ``.obsidian`` can dwarf user docs.
        ``os.walk`` swallows listing errors by default; ``strict`` re-raises
        them (see :meth:`iter_supported_files`).
        """
        for root, dirs, files in os.walk(
            self.root_path, onerror=raise_walk_error if strict else None
        ):
            # Mutating ``dirs`` controls os.walk's recursion; filtering a
            # yielded path after the fact would still pay the I/O cost.
            dirs[:] = [dirname for dirname in dirs if not dirname.startswith(".")]
            for filename in files:
                if filename.startswith("."):
                    continue
                yield Path(root) / filename

    @staticmethod
    def _loader_for(
        path: Path,
    ) -> TextLoader | PdfLoader | DocxLoader | PptxLoader | None:
        """Return a loader instance for the given file, or None.

        Returning ``None`` is how ``iter_supported_files`` discovers and
        ignores unsupported file types. Adding a new format means adding
        a branch here AND its suffix to :data:`SUPPORTED_SUFFIXES` — the
        rest of the pipeline is loader-agnostic.
        """
        suffix = path.suffix.lower()
        if suffix in {".md", ".txt"}:
            # Explicit UTF-8 encoding because LangChain's default
            # behaviour on Windows is locale-dependent and silently
            # mangles non-ASCII text.
            return TextLoader(str(path))
        if suffix == ".pdf":
            # PdfLoader splits per page (pypdf).
            return PdfLoader(str(path))
        if suffix == ".docx":
            return DocxLoader(str(path))
        if suffix == ".pptx":
            return PptxLoader(str(path))
        return None
