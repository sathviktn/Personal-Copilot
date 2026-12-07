"""Terminal states of ``GET /ingest/status`` and ``GET /ingest/defaults`` (#160).

A first-time user who drops three files into a chat, one of them an
unsupported format, must not be told the upload *failed* when two files
were added. These tests pin the contract the frontend switches on:

* every file added            → ``"done"``
* some added, some not        → ``"partial"`` (not an error), both counts set
* nothing added, ≥1 failure   → ``"error"``

They also pin ``GET /ingest/defaults``, the single source of truth the
Settings page reads so its chunk defaults can never drift from
``CHUNK_SIZE`` / ``CHUNK_OVERLAP`` again.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.api.ingest as ingest_api
import app.api.wiki as wiki_api
from app.core.config import settings


def _ingested(path: str, chunks: int = 2) -> dict:
    """Per-file artifact for a file that was embedded and stored."""
    return {"file_path": path, "status": "ingested", "chunks": chunks, "error": None}


def _failed(path: str, error: str = "Unsupported file type") -> dict:
    """Per-file artifact for a file that was skipped or failed."""
    return {"file_path": path, "status": "failed", "chunks": 0, "error": error}


def test_idle_status_reports_zero_failed() -> None:
    """The idle snapshot carries the ``failed`` count so the shape is stable."""
    ingest_api._ingest_status.reset(state="idle")

    snapshot = ingest_api._ingest_status.snapshot()

    assert snapshot["state"] == "idle"
    assert snapshot["failed"] == 0


def test_upload_with_every_file_added_is_done() -> None:
    """No failures → ``done`` with no error."""
    ingest_api._ingest_status.reset(state="running", folder_label="upload")

    ingest_api._ingest_status.complete_uploaded([_ingested("a.md"), _ingested("b.md")])

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "done"
    assert snapshot["documents"] == 2
    assert snapshot["failed"] == 0
    assert snapshot["error"] is None


def test_partial_upload_is_not_an_error() -> None:
    """Two added + one unsupported → ``partial`` carrying both counts."""
    ingest_api._ingest_status.reset(state="running", folder_label="upload")

    ingest_api._ingest_status.complete_uploaded(
        [_failed("photo.png"), _ingested("a.md", 3), _ingested("b.md", 1)]
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "partial"
    assert snapshot["documents"] == 2
    assert snapshot["failed"] == 1
    assert snapshot["chunks"] == 4
    assert snapshot["progress"] == 100
    assert snapshot["error"] is None
    assert len(snapshot["files"]) == 3


def test_upload_where_every_file_failed_stays_an_error() -> None:
    """Nothing added → ``error`` with the failure count in the message."""
    ingest_api._ingest_status.reset(state="running", folder_label="upload")

    ingest_api._ingest_status.complete_uploaded(
        [_failed("photo.png"), _failed("song.mp3")]
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "error"
    assert snapshot["documents"] == 0
    assert snapshot["failed"] == 2
    assert snapshot["error"] == "None of the 2 file(s) could be added"


def test_folder_ingest_with_some_failures_is_partial() -> None:
    """``POST /ingest`` folder jobs use the same terminal states as uploads."""
    ingest_api._ingest_status.reset(state="running", folder_label="/tmp/vault")

    ingest_api._ingest_status.complete(
        {
            "documents": 2,
            "chunks": 5,
            "files": [_ingested("a.md", 5), _failed("b.pdf", "embed failed")],
        }
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "partial"
    assert snapshot["failed"] == 1
    assert snapshot["error"] is None


def test_folder_ingest_where_every_file_failed_is_an_error() -> None:
    """A folder job that stored nothing reports ``error``, like an upload."""
    ingest_api._ingest_status.reset(state="running", folder_label="/tmp/vault")

    ingest_api._ingest_status.complete(
        {"documents": 1, "chunks": 0, "files": [_failed("b.pdf", "embed failed")]}
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "error"
    assert snapshot["error"] == "None of the 1 file(s) could be added"


@pytest.mark.asyncio
async def test_uploaded_ingest_with_one_unsupported_file_ends_partial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exact pass-through case from #160: 3 files, 1 rejected at staging."""

    class FakeIngestService:
        async def ingest_folder(self, *args: object, **kwargs: object) -> dict:
            return {"files": [_ingested("a.md"), _ingested("b.txt")]}

    temp_root = tmp_path / "upload"
    temp_root.mkdir()
    monkeypatch.setattr(ingest_api, "IngestService", FakeIngestService)
    monkeypatch.setattr(wiki_api, "_schedule_wiki_compile", lambda: None)
    ingest_api._ingest_status.reset(state="running", folder_label="upload")

    await ingest_api._run_uploaded_ingest(
        str(temp_root), "upload", [_failed("photo.png")]
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "partial"
    assert snapshot["documents"] == 2
    assert snapshot["failed"] == 1


def test_ingest_defaults_endpoint_returns_configured_chunk_settings() -> None:
    """``GET /ingest/defaults`` echoes ``CHUNK_SIZE`` / ``CHUNK_OVERLAP``."""
    from app.main import app

    resp = TestClient(app).get("/ingest/defaults")

    assert resp.status_code == 200
    assert resp.json() == {
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
    }


def test_ingest_defaults_follow_runtime_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The endpoint reads settings per request, so an override shows up."""
    from app.main import app

    monkeypatch.setattr(settings, "chunk_size", 640)
    monkeypatch.setattr(settings, "chunk_overlap", 64)

    resp = TestClient(app).get("/ingest/defaults")

    assert resp.json() == {"chunk_size": 640, "chunk_overlap": 64}
