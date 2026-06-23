"""Tests for the token-backed Google Drive connector.

These tests keep Phase 2's last connector slice deterministic: Drive
listing, nested folder traversal, and content loading all run against a
small fake HTTP client rather than a real Google account.
"""

import inspect

import pytest
from test_parser import _build_minimal_pdf


class FakeGoogleDriveResponse:
    """Minimal HTTP response double for Drive list/download calls."""

    def __init__(
        self,
        *,
        json_payload: dict | None = None,
        content: bytes = b"",
        text: str | None = None,
    ) -> None:
        self._json_payload = json_payload
        self.content = content
        self.text = (
            text
            if text is not None
            else content.decode("utf-8", errors="ignore")
        )

    def raise_for_status(self) -> None:
        """Match the subset of the httpx response API used in tests."""
        return None

    def json(self) -> dict:
        """Return the deterministic JSON payload configured by the test."""
        if self._json_payload is None:
            raise AssertionError("json() called on a non-JSON fake response")
        return self._json_payload


class FakeGoogleDriveConnectorHttpClient:
    """Route fake Drive API GET requests by URL and query parameters."""

    def __init__(self) -> None:
        self.get_requests: list[dict] = []

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, str] | None = None,
    ) -> FakeGoogleDriveResponse:
        """Record one GET and return the matching fake Drive response."""
        self.get_requests.append(
            {
                "url": url,
                "headers": headers,
                "params": params,
            }
        )

        if url.endswith("/drive/v3/files") and params is not None:
            query = params["q"]
            if "'root' in parents" in query:
                return FakeGoogleDriveResponse(
                    json_payload={
                        "files": [
                            {
                                "id": "folder-1",
                                "name": "Projects",
                                "mimeType": "application/vnd.google-apps.folder",
                            },
                            {
                                "id": "file-1",
                                "name": "notes.md",
                                "mimeType": "text/markdown",
                            },
                        ]
                    }
                )
            if "'folder-1' in parents" in query:
                return FakeGoogleDriveResponse(
                    json_payload={
                        "files": [
                            {
                                "id": "file-2",
                                "name": "Weekly Plan",
                                "mimeType": "application/vnd.google-apps.document",
                            },
                            {
                                "id": "file-3",
                                "name": "report.pdf",
                                "mimeType": "application/pdf",
                            },
                        ]
                    }
                )
            raise AssertionError(f"Unexpected Drive list query: {query}")

        if url.endswith("/drive/v3/files/file-1") and params == {"alt": "media"}:
            return FakeGoogleDriveResponse(content=b"# Notes\n\nDrive markdown body.\n")

        if url.endswith("/drive/v3/files/file-2/export"):
            assert params == {"mimeType": "text/plain"}
            return FakeGoogleDriveResponse(content=b"Google Doc body")

        if url.endswith("/drive/v3/files/file-3") and params == {"alt": "media"}:
            return FakeGoogleDriveResponse(content=_build_minimal_pdf("Drive PDF body"))

        raise AssertionError(f"Unexpected Drive GET request: {url} {params}")


def test_google_drive_connector_uses_constant_time_folder_queue() -> None:
    """Large Drive folder trees should not pay O(n) list pops per folder."""
    from app.connectors.google_drive import GoogleDriveConnector

    source = inspect.getsource(GoogleDriveConnector._alist_documents_with_client)

    assert "deque(" in source
    assert ".popleft()" in source
    assert ".pop(0)" not in source


@pytest.mark.asyncio
async def test_google_drive_connector_lists_supported_documents(tmp_path) -> None:
    """The connector should recurse folders and load text, Docs, and PDFs."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=FakeGoogleDriveConnectorHttpClient(),
    )

    documents = await connector.alist_documents()

    assert [doc.metadata["source"] for doc in documents] == [
        "notes.md",
        "Projects/Weekly Plan",
        "Projects/report.pdf",
    ]
    assert "Drive markdown body" in documents[0].page_content
    assert documents[1].page_content == "Google Doc body"
    assert "Drive PDF body" in documents[2].page_content


@pytest.mark.asyncio
async def test_google_drive_connector_replaces_invalid_markdown_bytes(
    tmp_path,
) -> None:
    """Malformed Drive text files should not abort the whole ingest job."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    class InvalidMarkdownHttpClient(FakeGoogleDriveConnectorHttpClient):
        """Return invalid UTF-8 bytes for the markdown media download."""

        async def get(self, url: str, *, headers: dict[str, str], params=None):
            if url.endswith("/drive/v3/files/file-1") and params == {"alt": "media"}:
                return FakeGoogleDriveResponse(content=b"valid \xff text")
            return await super().get(url, headers=headers, params=params)

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=InvalidMarkdownHttpClient(),
    )

    documents = await connector.alist_documents()

    assert "valid \ufffd text" in documents[0].page_content


@pytest.mark.asyncio
async def test_google_drive_connector_replaces_invalid_google_doc_bytes(
    tmp_path,
) -> None:
    """Malformed Google Docs text exports should be kept with replacement chars."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    class InvalidGoogleDocHttpClient(FakeGoogleDriveConnectorHttpClient):
        """Return invalid UTF-8 bytes for the Google Docs text export."""

        async def get(self, url: str, *, headers: dict[str, str], params=None):
            if url.endswith("/drive/v3/files/file-2/export"):
                return FakeGoogleDriveResponse(content=b"doc \xff body")
            return await super().get(url, headers=headers, params=params)

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=InvalidGoogleDocHttpClient(),
    )

    documents = await connector.alist_documents()

    assert "doc \ufffd body" in documents[1].page_content


@pytest.mark.asyncio
async def test_google_drive_connector_skips_unsupported_files(tmp_path) -> None:
    """Unsupported Drive MIME types should not abort ingestion."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    class UnsupportedOnlyHttpClient(FakeGoogleDriveConnectorHttpClient):
        async def get(self, url: str, *, headers: dict[str, str], params=None):
            self.get_requests.append(
                {"url": url, "headers": headers, "params": params}
            )
            if url.endswith("/drive/v3/files"):
                return FakeGoogleDriveResponse(
                    json_payload={
                        "files": [
                            {
                                "id": "sheet-1",
                                "name": "Budget",
                                "mimeType": "application/vnd.google-apps.spreadsheet",
                            }
                        ]
                    }
                )
            raise AssertionError(f"Unexpected Drive GET request: {url} {params}")

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=UnsupportedOnlyHttpClient(),
    )

    assert await connector.alist_documents() == []


@pytest.mark.asyncio
async def test_google_drive_connector_skips_single_file_failures(tmp_path) -> None:
    """One broken Drive file should not abort the rest of the folder ingest."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    class PartiallyBrokenHttpClient(FakeGoogleDriveConnectorHttpClient):
        async def get(self, url: str, *, headers: dict[str, str], params=None):
            if url.endswith("/drive/v3/files/file-2/export"):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad export")
            return await super().get(url, headers=headers, params=params)

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=PartiallyBrokenHttpClient(),
    )

    documents = await connector.alist_documents()

    assert [doc.metadata["source"] for doc in documents] == [
        "notes.md",
        "Projects/report.pdf",
    ]


@pytest.mark.asyncio
async def test_google_drive_pdf_temp_file_is_removed_when_write_fails(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial Drive PDF temp files should not remain after a write failure."""
    import app.connectors.google_drive as google_drive_module
    from app.connectors.google_drive import GoogleDriveConnector

    temp_path = tmp_path / "partial.pdf"

    class BrokenTempFile:
        def __enter__(self):
            temp_path.touch()
            self.name = str(temp_path)
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def write(self, data: bytes) -> None:
            raise OSError("disk full")

    monkeypatch.setattr(
        google_drive_module.tempfile,
        "NamedTemporaryFile",
        lambda **kwargs: BrokenTempFile(),
    )

    connector = GoogleDriveConnector(folder_id="root")

    with pytest.raises(OSError, match="disk full"):
        await connector._load_pdf_bytes(b"%PDF", "broken.pdf")

    assert not temp_path.exists()


@pytest.mark.asyncio
async def test_google_drive_connector_skips_single_folder_failures(tmp_path) -> None:
    """One inaccessible Drive folder should not abort the rest of the sync."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    class PartiallyRestrictedFolderHttpClient(FakeGoogleDriveConnectorHttpClient):
        async def get(self, url: str, *, headers: dict[str, str], params=None):
            if url.endswith("/drive/v3/files") and params is not None:
                query = params["q"]
                if "'folder-1' in parents" in query:
                    raise RuntimeError("restricted folder")
            return await super().get(url, headers=headers, params=params)

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=PartiallyRestrictedFolderHttpClient(),
    )

    documents = await connector.alist_documents()

    assert [doc.metadata["source"] for doc in documents] == ["notes.md"]


@pytest.mark.asyncio
async def test_google_drive_connector_does_not_revisit_seen_folders(tmp_path) -> None:
    """Folder ids should only be traversed once even if Drive repeats them."""
    from app.connectors.google_drive import GoogleDriveConnector
    from app.services.google_drive_auth import GoogleDriveAuthService

    class RepeatedFolderHttpClient(FakeGoogleDriveConnectorHttpClient):
        def __init__(self) -> None:
            super().__init__()
            self.folder_1_list_calls = 0

        async def get(self, url: str, *, headers: dict[str, str], params=None):
            if url.endswith("/drive/v3/files") and params is not None:
                query = params["q"]
                if "'root' in parents" in query:
                    return FakeGoogleDriveResponse(
                        json_payload={
                            "files": [
                                {
                                    "id": "folder-1",
                                    "name": "Projects",
                                    "mimeType": "application/vnd.google-apps.folder",
                                },
                                {
                                    "id": "folder-1",
                                    "name": "Projects alias",
                                    "mimeType": "application/vnd.google-apps.folder",
                                },
                            ]
                        }
                    )
                if "'folder-1' in parents" in query:
                    self.folder_1_list_calls += 1
                    return FakeGoogleDriveResponse(
                        json_payload={
                            "files": [
                                {
                                    "id": "file-1",
                                    "name": "notes.md",
                                    "mimeType": "text/markdown",
                                }
                            ]
                        }
                    )
            return await super().get(url, headers=headers, params=params)

    token_path = tmp_path / "google-drive-token.json"
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    http_client = RepeatedFolderHttpClient()
    connector = GoogleDriveConnector(
        folder_id="root",
        google_drive_auth=GoogleDriveAuthService(
            google_drive_client_id="client-123",
            google_drive_client_secret="secret-456",
            google_drive_redirect_uri="http://localhost:8000/google-drive/auth/callback",
            google_drive_token_path=token_path,
        ),
        http_client=http_client,
    )

    documents = await connector.alist_documents()

    assert [doc.metadata["source"] for doc in documents] == ["Projects/notes.md"]
    assert http_client.folder_1_list_calls == 1
