"""Local-folder source connector.

A connector's job is to enumerate documents from one source (a local
folder, a Google Drive root, a Slack channel, …) and yield them as
LangChain ``Document`` objects. The ingestion service is connector-
agnostic — it sees a stream of ``Document`` instances and doesn't care
where they came from.

Phase 2 keeps :class:`LocalFolderConnector` as the only active
connector. ``connectors/base.py`` defines the connector boundary and a
typed Google Drive stub, but real Drive ingestion stays disabled until
OAuth and token persistence are implemented.
"""

import os
from collections.abc import Iterable
from pathlib import Path

from langchain_community.document_loaders import PyPDFLoader, TextLoader
from langchain_core.documents import Document


class LocalFolderConnector:
    """Recursively reads ``.md`` and ``.pdf`` files from a folder tree.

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

    def list_documents(self) -> Iterable[Document]:
        """Yield every supported document under the root, in walk order.

        Each yielded ``Document`` carries ``metadata["source"]`` set to
        the vault-relative path. PDF loaders may emit *multiple* documents
        per file (one per page) — the ingestion service groups them by
        ``source`` to reset ``chunk_index`` per file.
        """
        for file_path in self._iter_files():
            yield from self.load_file(file_path)

    def iter_supported_files(self) -> Iterable[Path]:
        """Yield files that have a loader, preserving the connector walk order."""
        for file_path in self._iter_files():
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

    def _iter_files(self) -> Iterable[Path]:
        """Walk ``self.root_path`` and yield files, skipping dot-folders.

        ``os.walk`` lets us prune hidden directories in-place before
        traversal descends into them. That matters for large vaults where
        tool folders like ``.git`` or ``.obsidian`` can dwarf user docs.
        """
        for root, dirs, files in os.walk(self.root_path):
            # Mutating ``dirs`` controls os.walk's recursion; filtering a
            # yielded path after the fact would still pay the I/O cost.
            dirs[:] = [dirname for dirname in dirs if not dirname.startswith(".")]
            for filename in files:
                if filename.startswith("."):
                    continue
                yield Path(root) / filename

    @staticmethod
    def _loader_for(path: Path) -> TextLoader | PyPDFLoader | None:
        """Return a LangChain loader instance for the given file, or None.

        Returning ``None`` is how ``list_documents`` discovers and
        ignores unsupported file types. Adding a new format means adding
        a branch here — the rest of the pipeline is loader-agnostic.
        """
        suffix = path.suffix.lower()
        if suffix == ".md":
            # Explicit UTF-8 encoding because LangChain's default
            # behaviour on Windows is locale-dependent and silently
            # mangles non-ASCII Markdown.
            return TextLoader(str(path), encoding="utf-8")
        if suffix == ".pdf":
            # PyPDFLoader handles per-page splitting and encrypted PDFs.
            return PyPDFLoader(str(path))
        return None
