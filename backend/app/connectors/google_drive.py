"""Google Drive source connector.

This connector completes Phase 2's external-source story for one
pragmatic case: ingesting Markdown, plain-text, Google Docs, and PDFs
from a Drive folder using the locally persisted OAuth token created by
`google_drive_auth.py`.

Two design choices matter here:

1. The connector is async because Drive listing and downloads are HTTP
   bound. The ingestion service detects and awaits it without changing
   the local-folder path.
2. Drive-native Google Docs are exported as plain text. That keeps the
   content deterministic and loader-light while preserving the existing
   chunking and retrieval pipeline.
"""

import asyncio
import logging
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

from langchain_community.document_loaders import PyPDFLoader
from langchain_core.documents import Document

from app.services.google_drive_auth import GoogleDriveAuthService

logger = logging.getLogger(__name__)

GOOGLE_DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
GOOGLE_DRIVE_EXPORT_URL = "https://www.googleapis.com/drive/v3/files/{file_id}/export"
GOOGLE_DRIVE_FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
GOOGLE_DRIVE_DOC_MIME_TYPE = "application/vnd.google-apps.document"
GOOGLE_DRIVE_MARKDOWN_MIME_TYPES = {"text/markdown", "text/plain"}
GOOGLE_DRIVE_PDF_MIME_TYPE = "application/pdf"
SUPPORTED_GOOGLE_DRIVE_MIME_TYPES = (
    GOOGLE_DRIVE_MARKDOWN_MIME_TYPES
    | {GOOGLE_DRIVE_DOC_MIME_TYPE, GOOGLE_DRIVE_PDF_MIME_TYPE}
)


class GoogleDriveConnector:
    """Recursively enumerate and load supported files from one Drive folder."""

    def __init__(
        self,
        folder_id: str,
        google_drive_auth: GoogleDriveAuthService | None = None,
        http_client: Any | None = None,
    ) -> None:
        """Create a connector for one Drive folder root.

        Args:
            folder_id: The Drive folder id to enumerate, usually `"root"`.
            google_drive_auth: Token-management service; defaults to the
                environment-backed singleton config.
            http_client: Optional async HTTP client injected by tests.
        """
        self.folder_id = folder_id
        self.google_drive_auth = google_drive_auth or GoogleDriveAuthService()
        self.http_client = http_client

    async def alist_documents(self) -> list[Document]:
        """Return every supported document under the configured Drive folder."""
        if self.http_client is None:
            import httpx

            async with httpx.AsyncClient(timeout=20) as transient_client:
                return await self._alist_documents_with_client(transient_client)
        return await self._alist_documents_with_client(self.http_client)

    async def _alist_documents_with_client(self, http_client: Any) -> list[Document]:
        """Traverse the Drive folder tree and load supported file content."""
        access_token = await self.google_drive_auth.get_access_token(http_client)
        headers = {"Authorization": f"Bearer {access_token}"}
        documents: list[Document] = []
        queue: deque[tuple[str, Path]] = deque([(self.folder_id, Path())])
        visited_folders: set[str] = set()

        while queue:
            current_folder_id, relative_folder = queue.popleft()
            if current_folder_id in visited_folders:
                continue
            visited_folders.add(current_folder_id)
            try:
                folder_items = await self._list_folder_items(
                    http_client=http_client,
                    headers=headers,
                    folder_id=current_folder_id,
                )
            except Exception as exc:
                logger.warning(
                    "skipping Google Drive folder %s (%s): %s",
                    relative_folder.as_posix() or ".",
                    current_folder_id,
                    exc,
                )
                continue
            for item in folder_items:
                item_name = str(item["name"])
                item_path = relative_folder / item_name
                mime_type = str(item["mimeType"])
                if mime_type == GOOGLE_DRIVE_FOLDER_MIME_TYPE:
                    queue.append((str(item["id"]), item_path))
                    continue
                if mime_type not in SUPPORTED_GOOGLE_DRIVE_MIME_TYPES:
                    continue
                try:
                    documents.extend(
                        await self._load_file(
                            http_client=http_client,
                            headers=headers,
                            file_id=str(item["id"]),
                            file_path=item_path.as_posix(),
                            mime_type=mime_type,
                        )
                    )
                except Exception as exc:
                    logger.warning(
                        "skipping Google Drive file %s (%s): %s",
                        item_path.as_posix(),
                        item.get("id", "unknown"),
                        exc,
                    )

        return documents

    async def _list_folder_items(
        self,
        *,
        http_client: Any,
        headers: dict[str, str],
        folder_id: str,
    ) -> list[dict[str, Any]]:
        """Return one folder page at a time until the Drive listing is exhausted."""
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType)",
                "pageSize": "1000",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            response = await http_client.get(
                GOOGLE_DRIVE_FILES_URL,
                headers=headers,
                params=params,
            )
            response.raise_for_status()
            payload = response.json()
            items.extend(payload.get("files", []))
            page_token = payload.get("nextPageToken")
            if not page_token:
                return items

    async def _load_file(
        self,
        *,
        http_client: Any,
        headers: dict[str, str],
        file_id: str,
        file_path: str,
        mime_type: str,
    ) -> list[Document]:
        """Download one supported Drive file and normalize its metadata."""
        if mime_type in GOOGLE_DRIVE_MARKDOWN_MIME_TYPES:
            response = await http_client.get(
                f"{GOOGLE_DRIVE_FILES_URL}/{file_id}",
                headers=headers,
                params={"alt": "media"},
            )
            response.raise_for_status()
            return [
                Document(
                    page_content=response.content.decode(
                        "utf-8", errors="replace"
                    ),
                    metadata={"source": file_path},
                )
            ]

        if mime_type == GOOGLE_DRIVE_DOC_MIME_TYPE:
            response = await http_client.get(
                GOOGLE_DRIVE_EXPORT_URL.format(file_id=file_id),
                headers=headers,
                params={"mimeType": "text/plain"},
            )
            response.raise_for_status()
            return [
                Document(
                    page_content=response.content.decode(
                        "utf-8", errors="replace"
                    ),
                    metadata={"source": file_path},
                )
            ]

        if mime_type == GOOGLE_DRIVE_PDF_MIME_TYPE:
            response = await http_client.get(
                f"{GOOGLE_DRIVE_FILES_URL}/{file_id}",
                headers=headers,
                params={"alt": "media"},
            )
            response.raise_for_status()
            return await self._load_pdf_bytes(response.content, file_path)

        return []

    async def _load_pdf_bytes(self, pdf_bytes: bytes, file_path: str) -> list[Document]:
        """Parse a Drive PDF through the same loader path used for local files."""
        def write_temp() -> Path:
            """Write Drive PDF bytes to a temp file off the event loop."""
            path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    suffix=".pdf",
                    delete=False,
                ) as temp_file:
                    path = Path(temp_file.name)
                    temp_file.write(pdf_bytes)
                    return path
            except OSError:
                if path is not None:
                    path.unlink(missing_ok=True)
                raise

        temp_path: Path | None = None
        try:
            temp_path = await asyncio.to_thread(write_temp)
            documents = await asyncio.to_thread(PyPDFLoader(str(temp_path)).load)
        finally:
            if temp_path is not None:
                await asyncio.to_thread(temp_path.unlink, missing_ok=True)

        for document in documents:
            document.metadata["source"] = file_path
        return documents
