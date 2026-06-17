"""Connector abstraction for Phase 2 source integrations.

The ingestion pipeline consumes a stream of LangChain `Document`
objects. This module defines the small contract every source must obey
and a factory that turns typed Pydantic source configs into concrete
connectors for the two supported Phase 2 sources: local folders and
Google Drive.
"""

from collections.abc import Iterable
from pathlib import Path
from typing import Protocol, runtime_checkable

from langchain_core.documents import Document

from app.connectors.google_drive import GoogleDriveConnector
from app.connectors.local_folder import LocalFolderConnector
from app.models.schemas import GoogleDriveSourceConfig, LocalSourceConfig, SourceConfig


class SourceConnector(Protocol):
    """Abstract document source.

    Concrete connectors own discovery/loading and must yield documents
    with `metadata["source"]` set to a logical source-relative path.
    """

    def list_documents(self) -> Iterable[Document]:
        """Yield source documents for downstream chunking."""


@runtime_checkable
class AsyncSourceConnector(Protocol):
    """Async variant used by HTTP-backed connectors like Google Drive."""

    async def alist_documents(self) -> list[Document]:
        """Return source documents for downstream chunking."""


def connector_from_source(
    source: SourceConfig,
) -> SourceConnector | AsyncSourceConnector:
    """Build a concrete connector from a typed source config."""
    if isinstance(source, LocalSourceConfig):
        return LocalFolderConnector(root_path=Path(source.folder_path))
    if isinstance(source, GoogleDriveSourceConfig):
        return GoogleDriveConnector(folder_id=source.folder_id)
    raise TypeError(f"Unsupported source config: {type(source)!r}")
