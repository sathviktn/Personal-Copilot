"""Connector abstraction for source integrations other than local folders.

Local folders are ingested by ``IngestService.ingest_folder`` file by file
(``LocalFolderConnector`` walks and loads them), so they never come through
here. Other sources hand the pipeline a list of LangChain ``Document``
objects through :class:`AsyncSourceConnector`, built from a typed Pydantic
source config by :func:`connector_from_source`. Today that is Google Drive.
"""

from typing import Protocol

from langchain_core.documents import Document

from app.connectors.google_drive import GoogleDriveConnector
from app.models.schemas import GoogleDriveSourceConfig, SourceConfig


class AsyncSourceConnector(Protocol):
    """What a non-local source gives the pipeline (Google Drive today).

    Every document carries ``metadata["source"]`` set to a logical
    source-relative path.
    """

    async def alist_documents(self) -> list[Document]:
        """Return source documents for downstream chunking."""


def connector_from_source(source: SourceConfig) -> AsyncSourceConnector:
    """Build the connector for a non-local typed source config.

    Raises:
        TypeError: For a local folder (``ingest_folder`` handles those) or an
            unknown config type.
    """
    if isinstance(source, GoogleDriveSourceConfig):
        return GoogleDriveConnector(folder_id=source.folder_id)
    raise TypeError(f"Unsupported source config: {type(source)!r}")
