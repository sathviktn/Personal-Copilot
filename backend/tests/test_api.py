"""Integration tests for the FastAPI surface.

`/health` runs unconditionally (its internal Ollama/DB probes just
flip the bool fields). `/ingest` and `/query` are gated on the DB via
`require_db`, and the three `/query` tests are also gated on Ollama.
The `seeded_db` fixture creates a deterministic temporary corpus so
tests never depend on the gitignored local `workspace/` folder.
"""

import asyncio
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from test_google_drive_auth import FakeGoogleDriveHttpClient

import app.api.health as health_api
import app.api.ingest as ingest_api
import app.api.query as query_api
import app.api.watcher as watcher_api
import app.api.wiki as wiki_api
from app.core.jobs import SingletonTask


class FakeEmbeddings:
    """Deterministic embedding stub for API tests that exercise ingestion."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.01] * 768 for _ in texts]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)


class FakeBackgroundTasks:
    """Collect scheduled background calls without executing them."""

    def __init__(self) -> None:
        self.tasks: list[tuple] = []

    def add_task(self, func, *args, **kwargs) -> None:
        """Record a background task exactly like FastAPI would schedule it."""
        self.tasks.append((func, args, kwargs))


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(scope="session")
async def seeded_db(
    require_db, require_ollama, tmp_path_factory: pytest.TempPathFactory
):
    """Seed the test DB from controlled files instead of personal workspace data."""
    from conftest import reset_chunks_table

    from app.services.ingestion import IngestService

    vault = tmp_path_factory.mktemp("api-corpus")
    (vault / "sat-profile.md").write_text(
        "# Sat Profile\n\n"
        "Sat's skills include AI engineering, senior software engineering, "
        "DevOps, FastAPI, React, PostgreSQL, pgvector, and local RAG systems.\n\n"
        "The Personal Copilot project deadline is phase-based across multiple weeks.",
        encoding="utf-8",
    )
    await reset_chunks_table()
    await IngestService().ingest_folder(folder_path=str(vault), source_type="local")


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_google_drive_auth_url_requires_config(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The auth URL endpoint reports missing Google OAuth env vars clearly."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    monkeypatch.setattr(main_module.settings, "google_drive_client_id", "")
    monkeypatch.setattr(main_module.settings, "google_drive_client_secret", "")

    resp = client.get("/google-drive/auth/url")

    assert resp.status_code == 400
    assert "GOOGLE_CLIENT_ID" in resp.json()["detail"]


def test_google_drive_routes_are_disabled_by_default(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive auth/status routes should stay gated off until the OAuth app exists."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", False)

    auth_resp = client.get("/google-drive/auth/url")
    status_resp = client.get("/google-drive/status")

    assert auth_resp.status_code == 404
    assert auth_resp.json()["detail"] == "Google Drive integration is disabled"
    assert status_resp.status_code == 404
    assert status_resp.json()["detail"] == "Google Drive integration is disabled"


def test_google_drive_auth_url_endpoint_returns_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The auth URL endpoint exposes the browser URL without leaking secrets."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    monkeypatch.setattr(main_module.settings, "google_drive_client_id", "client-123")
    monkeypatch.setattr(
        main_module.settings, "google_drive_client_secret", "secret-456"
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_redirect_uri",
        "http://localhost:8000/google-drive/auth/callback",
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_token_path",
        str(tmp_path / "google-drive-token.json"),
    )

    resp = client.get("/google-drive/auth/url", params={"state": "local-dev"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["authorization_url"].startswith(
        "https://accounts.google.com/o/oauth2/v2/auth?"
    )
    assert "client-123" in body["authorization_url"]
    assert "secret-456" not in body["authorization_url"]


def test_google_drive_auth_url_ignores_client_supplied_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The backend must own OAuth state generation to preserve CSRF protection."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    monkeypatch.setattr(main_module.settings, "google_drive_client_id", "client-123")
    monkeypatch.setattr(
        main_module.settings, "google_drive_client_secret", "secret-456"
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_redirect_uri",
        "http://localhost:8000/google-drive/auth/callback",
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_token_path",
        str(tmp_path / "google-drive-token.json"),
    )

    resp = client.get("/google-drive/auth/url", params={"state": "attacker-state"})

    assert resp.status_code == 200
    authorization_url = resp.json()["authorization_url"]
    assert "attacker-state" not in authorization_url
    assert client.cookies.get("google_drive_auth_state") != "attacker-state"


def test_google_drive_auth_callback_saves_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The OAuth callback endpoint exchanges the code and stores token JSON."""
    import app.main as main_module

    token_path = tmp_path / "google-drive-token.json"
    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    monkeypatch.setattr(main_module.settings, "google_drive_client_id", "client-123")
    monkeypatch.setattr(
        main_module.settings, "google_drive_client_secret", "secret-456"
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_redirect_uri",
        "http://localhost:8000/google-drive/auth/callback",
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_token_path",
        str(token_path),
    )
    main_module.app.state.http_client = FakeGoogleDriveHttpClient(
        payload={
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
    )
    client.cookies.set("google_drive_auth_state", "local-dev")

    resp = client.get(
        "/google-drive/auth/callback",
        params={"code": "oauth-code", "state": "local-dev"},
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "status": "authenticated",
        "token_saved": True,
        "token_path": str(token_path),
    }
    assert token_path.exists()
    set_cookie = resp.headers["set-cookie"]
    assert "google_drive_auth_state=" in set_cookie
    assert "Max-Age=0" in set_cookie


def test_google_drive_auth_url_sets_state_cookie(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The auth URL endpoint generates and stores an OAuth state nonce."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    monkeypatch.setattr(main_module.settings, "google_drive_client_id", "client-123")
    monkeypatch.setattr(
        main_module.settings, "google_drive_client_secret", "secret-456"
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_token_path",
        str(tmp_path / "google-drive-token.json"),
    )

    resp = client.get("/google-drive/auth/url")

    assert resp.status_code == 200
    state = parse_qs(urlparse(resp.json()["authorization_url"]).query)["state"][0]
    assert state
    assert client.cookies.get("google_drive_auth_state") == state


def test_google_drive_auth_callback_rejects_invalid_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The OAuth callback must reject requests with the wrong state value."""
    import app.main as main_module

    token_path = tmp_path / "google-drive-token.json"
    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    monkeypatch.setattr(main_module.settings, "google_drive_client_id", "client-123")
    monkeypatch.setattr(
        main_module.settings, "google_drive_client_secret", "secret-456"
    )
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_token_path",
        str(token_path),
    )
    main_module.app.state.http_client = FakeGoogleDriveHttpClient(
        payload={
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
    )
    client.cookies.set("google_drive_auth_state", "expected-state")

    resp = client.get(
        "/google-drive/auth/callback",
        params={"code": "oauth-code", "state": "wrong-state"},
    )

    assert resp.status_code == 400
    assert resp.json()["detail"] == "Invalid Google Drive OAuth state"
    assert main_module.app.state.http_client.requests == []
    assert not token_path.exists()


def test_google_drive_status_reports_saved_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The frontend needs a cheap status probe before opening OAuth again."""
    import app.main as main_module

    token_path = tmp_path / "google-drive-token.json"
    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    token_path.write_text('{"access_token": "drive-access-token"}', encoding="utf-8")
    monkeypatch.setattr(
        main_module.settings,
        "google_drive_token_path",
        str(token_path),
    )

    resp = client.get("/google-drive/status")

    assert resp.status_code == 200
    assert resp.json() == {
        "connected": True,
        "token_path": str(token_path),
    }


@pytest.mark.asyncio
async def test_lifespan_continues_when_db_initialization_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup should not prevent /health from reporting DB as unavailable."""
    import app.main as main_module

    async def fail_init_db() -> None:
        raise ConnectionError("database is still starting")

    monkeypatch.setattr(main_module, "init_db", fail_init_db)

    async with main_module.lifespan(main_module.app):
        assert True


@pytest.mark.asyncio
async def test_lifespan_removes_orphan_upload_temp_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup should clean temp upload folders left by crashed ingest jobs."""
    import app.main as main_module

    orphan = tmp_path / "personal-copilot-upload-leftover"
    unrelated = tmp_path / "other-temp"
    orphan.mkdir()
    unrelated.mkdir()
    (orphan / "partial.md").write_text("# Partial", encoding="utf-8")

    async def fake_init_db() -> None:
        return None

    monkeypatch.setattr(main_module, "init_db", fake_init_db)
    monkeypatch.setattr(ingest_api.tempfile, "gettempdir", lambda: str(tmp_path))

    async with main_module.lifespan(main_module.app):
        assert not orphan.exists()
        assert unrelated.exists()


def test_ingest_endpoint_accepts_folder(
    require_db,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """POST /ingest returns {'status': 'started'} (work happens in background)."""
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    vault = tmp_path / "ingest-corpus"
    vault.mkdir()
    (vault / "notes.md").write_text(
        "# Notes\n\nSat works on local RAG.",
        encoding="utf-8",
    )

    resp = client.post("/ingest", json={"folder_path": str(vault)})

    assert resp.status_code in (200, 202)
    assert resp.json().get("status") == "started"


def test_ingest_endpoint_accepts_typed_local_source(
    require_db,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """POST /ingest accepts the Phase 2 discriminated source payload."""
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    vault = tmp_path / "typed-ingest-corpus"
    vault.mkdir()
    (vault / "notes.md").write_text(
        "# Notes\n\nSat works on local RAG.",
        encoding="utf-8",
    )

    resp = client.post(
        "/ingest",
        json={"source": {"type": "local", "folder_path": str(vault)}},
    )

    assert resp.status_code in (200, 202)
    assert resp.json().get("status") == "started"


def test_wiki_status_endpoint(client: TestClient) -> None:
    """GET /wiki/status exposes compiler state without requiring Ollama."""
    resp = client.get("/wiki/status")

    assert resp.status_code == 200
    assert resp.json()["state"] in {"idle", "running", "done", "error"}


@pytest.mark.asyncio
async def test_compile_wiki_rejects_concurrent_job() -> None:
    """Manual wiki compiles should not spawn parallel background jobs."""

    original_status = dict(wiki_api._wiki_status)
    wiki_api._wiki_status.update(state="running", error=None)
    try:
        with pytest.raises(HTTPException) as exc_info:
            await wiki_api.compile_wiki(FakeBackgroundTasks())
    finally:
        wiki_api._wiki_status.update(original_status)

    assert exc_info.value.status_code == 409
    assert "already running" in exc_info.value.detail


@pytest.mark.asyncio
async def test_compile_wiki_marks_status_running_before_background_task() -> None:
    """The endpoint should close the double-click race before the task starts."""

    original_status = dict(wiki_api._wiki_status)
    wiki_api._wiki_status.update(state="idle", error=None)
    background = FakeBackgroundTasks()
    try:
        response = await wiki_api.compile_wiki(background)

        assert response.status == "started"
        assert wiki_api._wiki_status["state"] == "running"
        assert len(background.tasks) == 1
        assert background.tasks[0][2] == {"status_reserved": True}
    finally:
        wiki_api._wiki_status.update(original_status)


@pytest.mark.asyncio
async def test_run_wiki_compile_skips_unreserved_overlap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automatic compiles should not overlap an already-running job."""

    class UnexpectedWikiCompiler:
        def __init__(self):
            raise AssertionError("overlapping compiler should not start")

    original_status = dict(wiki_api._wiki_status)
    wiki_api._wiki_status.update(state="running", error=None)
    monkeypatch.setattr(wiki_api, "WikiCompiler", UnexpectedWikiCompiler)
    try:
        await wiki_api._run_wiki_compile()

        assert wiki_api._wiki_status["state"] == "running"
    finally:
        wiki_api._wiki_status.update(original_status)


@pytest.mark.asyncio
async def test_run_wiki_compile_reruns_after_overlap_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automatic wiki requests during a compile should run after it finishes."""

    compile_calls = 0
    overlap_recorded = asyncio.Event()
    allow_first_compile_to_finish = asyncio.Event()

    class BlockingWikiCompiler:
        async def compile_and_store(self, raw_docs):
            nonlocal compile_calls
            compile_calls += 1
            if compile_calls == 1:
                overlap_recorded.set()
                await allow_first_compile_to_finish.wait()
            return {"pages": 1, "chunks": 1}

    async def fake_raw_documents():
        return []

    original_status = dict(wiki_api._wiki_status)
    wiki_api._wiki_status.update(state="idle", error=None)
    monkeypatch.setattr(wiki_api, "WikiCompiler", BlockingWikiCompiler)
    monkeypatch.setattr(wiki_api, "_raw_documents_from_db", fake_raw_documents)
    try:
        first_compile = asyncio.create_task(
            wiki_api._run_wiki_compile(status_reserved=True)
        )
        await overlap_recorded.wait()
        await wiki_api._run_wiki_compile()
        allow_first_compile_to_finish.set()
        await first_compile

        assert compile_calls == 2
        assert wiki_api._wiki_status["state"] == "done"
    finally:
        wiki_api._wiki_status.update(original_status)


@pytest.mark.asyncio
async def test_run_wiki_compile_resets_status_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelled automatic wiki jobs should not leave the compiler stuck running."""

    class CancelledWikiCompiler:
        async def compile_and_store(self, raw_docs):
            raise asyncio.CancelledError

    async def fake_raw_documents():
        return []

    original_status = dict(wiki_api._wiki_status)
    monkeypatch.setattr(wiki_api, "WikiCompiler", CancelledWikiCompiler)
    monkeypatch.setattr(wiki_api, "_raw_documents_from_db", fake_raw_documents)
    try:
        with pytest.raises(asyncio.CancelledError):
            await wiki_api._run_wiki_compile()

        assert wiki_api._wiki_status["state"] == "idle"
        assert wiki_api._wiki_status["error"] == "Cancelled"
    finally:
        wiki_api._wiki_status.update(original_status)


def test_watcher_status_endpoint(client: TestClient) -> None:
    """GET /watcher/status exposes opt-in watcher state."""
    resp = client.get("/watcher/status")

    assert resp.status_code == 200
    assert resp.json()["state"] in {"idle", "running", "error"}


@pytest.mark.asyncio
async def test_watcher_loop_marks_status_error_on_poll_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Polling failures should stop reporting the watcher as running."""
    from app.services.watcher import WatcherService

    async def fail_ingest(_: list[Path]) -> None:
        raise RuntimeError("database unavailable")

    note = tmp_path / "notes.md"
    note.write_text("# Before", encoding="utf-8")
    watcher = WatcherService(
        folder_path=tmp_path,
        on_batch=fail_ingest,
        debounce_seconds=0,
    )
    watcher.start()
    note.write_text("# After", encoding="utf-8")
    monkeypatch.setattr(watcher_api, "_watcher", watcher)

    await watcher_api._watcher_loop()

    status = watcher.status()
    assert status.state == "error"
    assert status.error == "database unavailable"


@pytest.mark.asyncio
async def test_watcher_start_rejects_project_source_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual watcher start must not monitor the application source tree."""
    import app.main as main_module

    monkeypatch.setattr(
        main_module.settings,
        "docs_folder",
        str(watcher_api.PROJECT_ROOT),
    )
    monkeypatch.setattr(watcher_api, "_watcher", None)
    monkeypatch.setattr(watcher_api, "_watcher_task", SingletonTask())
    monkeypatch.setattr(watcher_api, "_watcher_folder_path", None)

    with pytest.raises(HTTPException) as exc_info:
        await watcher_api.watcher_start()

    assert exc_info.value.status_code == 400
    assert "workspace/" in exc_info.value.detail


def test_ensure_watcher_skips_project_source_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-start should ignore repo paths instead of watching README/docs."""

    class ForbiddenWatcherService:
        def __init__(self, *args, **kwargs) -> None:
            raise AssertionError("source folders should not be watched")

    monkeypatch.setattr(watcher_api, "WatcherService", ForbiddenWatcherService)
    monkeypatch.setattr(watcher_api, "_watcher", None)
    monkeypatch.setattr(watcher_api, "_watcher_task", SingletonTask())
    monkeypatch.setattr(watcher_api, "_watcher_folder_path", None)

    watcher_api._ensure_watcher_for_folder(watcher_api.PROJECT_ROOT / "backend")

    assert watcher_api._watcher is None


def test_ingest_upload_accepts_folder_files(
    require_db, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /ingest/upload accepts browser-picked folder files."""
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: FakeEmbeddings())
    files = [
        (
            "files",
            (
                "notes.md",
                b"# Upload Notes\n\nSat works on local RAG.",
                "text/markdown",
            ),
        )
    ]
    data = {"folder_label": "picked-folder", "relative_paths": "notes.md"}

    resp = client.post("/ingest/upload", data=data, files=files)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "started"
    status = client.get("/ingest/status").json()
    assert status["folder_label"] == "picked-folder"
    assert status["files"][0]["file_path"] == "notes.md"
    assert status["files"][0]["status"] == "ingested"


def test_ingest_upload_rejects_oversized_files(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files over the configured per-file limit become failed artifacts."""
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "max_upload_file_mb", 1)

    resp = client.post(
        "/ingest/upload",
        data={"folder_label": "picked-folder", "relative_paths": "large.md"},
        files=[
            (
                "files",
                ("large.md", b"x" * (1024 * 1024 + 1), "text/markdown"),
            )
        ],
    )

    assert resp.status_code == 200
    status = client.get("/ingest/status").json()
    assert status["files"] == [
        {
            "file_path": "large.md",
            "status": "failed",
            "chunks": 0,
            "error": "File exceeds 1 MB limit",
        }
    ]


def test_ingest_status_store_returns_isolated_snapshots() -> None:
    """Status snapshots must not expose mutable store internals."""
    from app.api.ingest import IngestStatusStore

    store = IngestStatusStore()
    snapshot = store.snapshot()
    snapshot["files"].append(
        {"file_path": "leaked.md", "status": "failed", "chunks": 0}
    )
    snapshot["state"] = "done"

    fresh_snapshot = store.snapshot()
    assert fresh_snapshot["files"] == []
    assert fresh_snapshot["state"] == "idle"


def test_system_prompt_for_fast_mode_includes_style() -> None:
    """Mode-specific prompts append the requested answer style."""
    from app.services.rag_service import _system_prompt_for_mode

    assert "1–3 sentences maximum" in _system_prompt_for_mode("fast")


def test_reset_ingest_status_sets_running_state() -> None:
    """Compatibility reset helper should still delegate to the status store."""

    ingest_api._ingest_status.reset(state="running", folder_label="manual")

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "running"
    assert snapshot["folder_label"] == "manual"
    ingest_api._ingest_status.fail("test cleanup")


def test_progress_with_zero_total_does_not_divide() -> None:
    """Progress callbacks may report zero files without changing percent math."""

    ingest_api._ingest_status.reset(state="running", folder_label="manual")
    ingest_api._on_progress("empty.md", 0, 0)

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["documents"] == 0
    assert snapshot["progress"] == 0
    ingest_api._ingest_status.fail("test cleanup")


def test_progress_with_positive_total_updates_percent() -> None:
    """Normal progress events should map into the 5-95 percent band."""

    ingest_api._ingest_status.reset(state="running", folder_label="manual")
    ingest_api._on_progress("notes.md", 1, 2)

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["documents"] == 2
    assert snapshot["documents_done"] == 1
    assert snapshot["progress"] == 50
    ingest_api._ingest_status.fail("test cleanup")


@pytest.mark.asyncio
async def test_health_dependency_probes_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Health probes should return false rather than leaking dependency errors."""

    class BrokenClient:
        async def get(self, url: str):
            raise OSError("ollama down")

    class BrokenSession:
        async def __aenter__(self):
            raise OSError("db down")

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

    monkeypatch.setattr(health_api, "AsyncSessionLocal", lambda: BrokenSession())

    assert await health_api._ollama_healthy(BrokenClient()) is False
    assert await health_api._db_healthy() is False


@pytest.mark.asyncio
async def test_db_health_returns_true_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful SELECT 1 should mark the DB dependency healthy."""

    class HealthySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

        async def execute(self, stmt) -> None:
            return None

    monkeypatch.setattr(health_api, "AsyncSessionLocal", lambda: HealthySession())

    assert await health_api._db_healthy() is True


@pytest.mark.asyncio
async def test_ollama_health_returns_true_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful Ollama root probe should mark the dependency healthy."""
    import app.main as main_module

    class HealthyResponse:
        status_code = 200

    class HealthyClient:
        async def get(self, url: str):
            assert url == main_module.settings.ollama_base_url
            return HealthyResponse()

    assert await health_api._ollama_healthy(HealthyClient()) is True


@pytest.mark.asyncio
async def test_lifespan_closes_http_client_and_disposes_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lifespan owns and closes the shared HTTP client and DB engine."""
    import app.main as main_module

    events: list[str] = []

    class ManagedClient:
        async def aclose(self) -> None:
            events.append("http-close")

    class ManagedEngine:
        async def dispose(self) -> None:
            events.append("engine-dispose")

    async def fake_init_db() -> None:
        events.append("init")

    monkeypatch.setattr(
        main_module.httpx,
        "AsyncClient",
        lambda timeout: ManagedClient(),
    )
    monkeypatch.setattr(main_module, "engine", ManagedEngine())
    monkeypatch.setattr(main_module, "init_db", fake_init_db)

    async with main_module.lifespan(main_module.app):
        events.append("inside")
        assert isinstance(main_module.app.state.http_client, ManagedClient)

    assert events == ["init", "inside", "http-close", "engine-dispose"]


@pytest.mark.asyncio
async def test_lifespan_initializes_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """FastAPI lifespan should call init_db before yielding control."""
    import app.main as main_module

    calls: list[str] = []

    async def fake_init_db() -> None:
        calls.append("init")

    monkeypatch.setattr(main_module, "init_db", fake_init_db)

    async with main_module.lifespan(main_module.app):
        calls.append("inside")

    assert calls == ["init", "inside"]


def _local_request(folder_path: str):
    """A typed local-folder ``POST /ingest`` body."""
    from app.models.schemas import IngestRequest

    return IngestRequest.model_validate(
        {"source": {"type": "local", "folder_path": folder_path}}
    )


@pytest.mark.asyncio
async def test_run_ingest_updates_done_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Background folder ingest should mark the status store done on success."""

    scheduled_wiki: list[float] = []
    started_watchers: list[str] = []

    class FakeIngestService:
        async def ingest_source(self, source, progress):
            progress("scanned", 0, 1)
            return {"documents": 1, "chunks": 2, "files": [{"file_path": "a.md"}]}

    monkeypatch.setattr(ingest_api, "IngestService", FakeIngestService)
    monkeypatch.setattr(
        wiki_api,
        "_schedule_wiki_compile",
        lambda debounce_seconds=None: scheduled_wiki.append(debounce_seconds or 0),
    )
    monkeypatch.setattr(
        watcher_api,
        "_ensure_watcher_for_folder",
        lambda folder_path: started_watchers.append(folder_path),
    )
    ingest_api._ingest_status.reset(state="running", folder_label="manual")

    await ingest_api._run_ingest(_local_request("/tmp/vault"))

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "done"
    assert snapshot["chunks"] == 2
    assert started_watchers == ["/tmp/vault"]
    assert len(scheduled_wiki) == 1


@pytest.mark.asyncio
async def test_run_ingest_records_background_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Background folder ingest exceptions should surface through status."""

    class BrokenIngestService:
        async def ingest_source(self, source, progress):
            raise RuntimeError("ingest failed")

    monkeypatch.setattr(ingest_api, "IngestService", BrokenIngestService)
    ingest_api._ingest_status.reset(state="running", folder_label="manual")

    await ingest_api._run_ingest(_local_request("/tmp/vault"))

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "error"
    assert snapshot["error"] == "ingest failed"


@pytest.mark.asyncio
async def test_watcher_change_ingests_only_changed_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Watcher changes should replace only the touched file's raw chunks."""

    changed_file = tmp_path / "notes.md"
    changed_file.write_text("# Notes", encoding="utf-8")
    scheduled_wiki: list[float] = []
    ingested_paths: list[Path] = []

    class FakeIngestService:
        async def ingest_local_path(
            self, folder_path, file_path, namespace="raw", source_id=None
        ):
            assert folder_path == tmp_path
            assert namespace == "raw"
            ingested_paths.append(file_path)

    monkeypatch.setattr(watcher_api, "IngestService", FakeIngestService)
    monkeypatch.setattr(
        wiki_api,
        "_schedule_wiki_compile",
        lambda debounce_seconds=None: scheduled_wiki.append(debounce_seconds or 0),
    )

    await watcher_api._watcher_ingest([changed_file], folder_path=tmp_path)

    assert ingested_paths == [changed_file]
    assert len(scheduled_wiki) == 1


@pytest.mark.asyncio
async def test_watcher_change_deletes_removed_file_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Watcher deletes should remove only the deleted file's raw chunks."""

    deleted_file = tmp_path / "notes.md"
    scheduled_wiki: list[float] = []
    deleted_paths: list[tuple[Path, Path, str]] = []

    class FakeIngestService:
        async def delete_local_path(
            self, folder_path, file_path, namespace="raw", source_id=None
        ):
            deleted_paths.append((folder_path, file_path, namespace))

    monkeypatch.setattr(watcher_api, "IngestService", FakeIngestService)
    monkeypatch.setattr(
        wiki_api,
        "_schedule_wiki_compile",
        lambda debounce_seconds=None: scheduled_wiki.append(debounce_seconds or 0),
    )

    await watcher_api._watcher_ingest([deleted_file], folder_path=tmp_path)

    assert deleted_paths == [(tmp_path, deleted_file, "raw")]
    assert len(scheduled_wiki) == 1


@pytest.mark.asyncio
async def test_watcher_change_failure_does_not_stop_polling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One malformed or locked file should not terminate the watcher loop."""

    changed_file = tmp_path / "broken.md"
    changed_file.write_text("# Broken", encoding="utf-8")
    scheduled_wiki: list[float] = []

    class BrokenIngestService:
        async def ingest_local_path(
            self, folder_path, file_path, namespace="raw", source_id=None
        ):
            raise RuntimeError("temporary file failure")

    monkeypatch.setattr(watcher_api, "IngestService", BrokenIngestService)
    monkeypatch.setattr(
        wiki_api,
        "_schedule_wiki_compile",
        lambda debounce_seconds=None: scheduled_wiki.append(debounce_seconds or 0),
    )

    await watcher_api._watcher_ingest([changed_file], folder_path=tmp_path)

    assert scheduled_wiki == []
    assert "temporary file failure" in caplog.text


@pytest.mark.asyncio
async def test_watcher_batch_processes_every_path_and_schedules_wiki_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#36: one batch = one job; a bad file doesn't stop the rest; one wiki run."""
    kept = [tmp_path / f"n{i}.md" for i in range(3)]
    for f in kept:
        f.write_text("x", encoding="utf-8")
    broken = tmp_path / "broken.md"
    broken.write_text("x", encoding="utf-8")
    gone = tmp_path / "gone.md"  # never written: treated as deleted
    scheduled_wiki: list[float] = []
    calls: list[tuple[str, Path]] = []
    services: list[object] = []

    class FakeIngestService:
        def __init__(self) -> None:
            services.append(self)

        async def ingest_local_path(
            self, folder_path, file_path, namespace="raw", source_id=None
        ):
            if file_path == broken:
                raise RuntimeError("bad file")
            calls.append(("ingest", file_path))

        async def delete_local_path(
            self, folder_path, file_path, namespace="raw", source_id=None
        ):
            calls.append(("delete", file_path))

    monkeypatch.setattr(watcher_api, "IngestService", FakeIngestService)
    monkeypatch.setattr(
        wiki_api,
        "_schedule_wiki_compile",
        lambda debounce_seconds=None: scheduled_wiki.append(debounce_seconds or 0),
    )

    await watcher_api._watcher_ingest([*kept, broken, gone], folder_path=tmp_path)

    assert calls == [("ingest", f) for f in kept] + [("delete", gone)]
    assert len(services) == 1  # one service for the whole batch
    assert len(scheduled_wiki) == 1


@pytest.mark.asyncio
async def test_schedule_wiki_compile_noop_when_auto_compile_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-compile scheduling must not start a task unless explicitly enabled."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "wiki_auto_compile_enabled", False)
    fresh_task = SingletonTask()
    monkeypatch.setattr(wiki_api, "_wiki_compile_task", fresh_task)

    wiki_api._schedule_wiki_compile()

    assert fresh_task.is_running() is False


@pytest.mark.asyncio
async def test_schedule_wiki_compile_runs_when_auto_compile_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-compile scheduling starts the debounce task when explicitly enabled."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "wiki_auto_compile_enabled", True)
    fresh_task = SingletonTask()
    monkeypatch.setattr(wiki_api, "_wiki_compile_task", fresh_task)

    wiki_api._schedule_wiki_compile(debounce_seconds=0)

    assert fresh_task.is_running() is True
    fresh_task.cancel()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_watcher_loop_continues_after_poll_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient watcher poll errors should not terminate the background loop."""

    class FakeWatcher:
        def __init__(self) -> None:
            self.polls = 0
            self.errors: list[str] = []

        def status(self):
            state = "running" if self.polls < 2 else "idle"
            return type("Status", (), {"state": state})()

        async def poll_once(self):
            self.polls += 1
            if self.polls == 1:
                raise RuntimeError("temporary poll failure")

        def mark_error(self, error: str) -> None:
            self.errors.append(error)

    watcher = FakeWatcher()

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(watcher_api, "_watcher", watcher)
    monkeypatch.setattr(watcher_api.asyncio, "sleep", fake_sleep)

    await watcher_api._watcher_loop()

    assert watcher.polls == 2
    assert watcher.errors == ["temporary poll failure"]


@pytest.mark.asyncio
async def test_run_uploaded_ingest_cleans_temp_and_records_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uploaded ingest should merge initial failures and remove the temp tree."""

    class FakeIngestService:
        async def ingest_folder(self, *args, **kwargs):
            return {
                "files": [
                    {
                        "file_path": "ok.md",
                        "status": "ingested",
                        "chunks": 1,
                        "error": None,
                    }
                ]
            }

    temp_root = tmp_path / "upload"
    temp_root.mkdir()
    monkeypatch.setattr(ingest_api, "IngestService", FakeIngestService)
    ingest_api._ingest_status.reset(state="running", folder_label="upload")

    await ingest_api._run_uploaded_ingest(str(temp_root), "upload", [])

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "done"
    assert snapshot["documents"] == 1
    assert not temp_root.exists()


@pytest.mark.asyncio
async def test_run_uploaded_ingest_records_failure_and_cleans_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uploaded ingest failures should still remove temporary files."""

    class BrokenIngestService:
        async def ingest_folder(self, *args, **kwargs):
            raise RuntimeError("upload failed")

    temp_root = tmp_path / "upload"
    temp_root.mkdir()
    monkeypatch.setattr(ingest_api, "IngestService", BrokenIngestService)
    ingest_api._ingest_status.reset(state="running", folder_label="upload")

    await ingest_api._run_uploaded_ingest(str(temp_root), "upload", [])

    snapshot = ingest_api._ingest_status.snapshot()
    assert snapshot["state"] == "error"
    assert snapshot["error"] == "upload failed"
    assert not temp_root.exists()


@pytest.mark.asyncio
async def test_ingest_initializes_status_before_background_task() -> None:
    """Polling immediately after POST /ingest should see the new running job."""
    from app.models.schemas import IngestRequest

    ingest_api._ingest_status.complete(
        {"documents": 2, "chunks": 4, "files": [{"file_path": "old.md"}]}
    )
    background = FakeBackgroundTasks()

    resp = await ingest_api.ingest(
        IngestRequest(folder_path="/tmp/new-vault"),
        background,
    )

    assert resp == {"status": "started"}
    assert ingest_api._ingest_status.snapshot()["state"] == "running"
    assert ingest_api._ingest_status.snapshot()["folder_label"] == "/tmp/new-vault"
    assert len(background.tasks) == 1


@pytest.mark.asyncio
async def test_ingest_initializes_status_for_google_drive_background_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive ingests should expose a readable label on the polling endpoint."""
    import app.main as main_module
    from app.models.schemas import IngestRequest

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", True)
    ingest_api._ingest_status.complete(
        {"documents": 1, "chunks": 2, "files": [{"file_path": "old.md"}]}
    )
    background = FakeBackgroundTasks()

    resp = await ingest_api.ingest(
        IngestRequest.model_validate(
            {"source": {"type": "google_drive", "folder_id": "root"}}
        ),
        background,
    )

    assert resp == {"status": "started"}
    assert ingest_api._ingest_status.snapshot()["state"] == "running"
    assert ingest_api._ingest_status.snapshot()["folder_label"] == "Google Drive: root"
    assert len(background.tasks) == 1


@pytest.mark.asyncio
async def test_ingest_rejects_google_drive_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive ingest requests should be blocked behind the backend feature flag."""
    import app.main as main_module
    from app.models.schemas import IngestRequest

    monkeypatch.setattr(main_module.settings, "google_drive_enabled", False)
    background = FakeBackgroundTasks()

    with pytest.raises(HTTPException) as exc_info:
        await ingest_api.ingest(
            IngestRequest.model_validate(
                {"source": {"type": "google_drive", "folder_id": "root"}}
            ),
            background,
        )

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Google Drive integration is disabled"
    assert background.tasks == []


@pytest.mark.asyncio
async def test_ingest_rejects_concurrent_job() -> None:
    """A second folder ingest must not start while one is already running."""
    from app.models.schemas import IngestRequest

    ingest_api._ingest_status.reset(state="running", folder_label="active")

    with pytest.raises(HTTPException) as exc_info:
        await ingest_api.ingest(
            IngestRequest(folder_path="/tmp/new-vault"),
            FakeBackgroundTasks(),
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "An ingestion job is already running"
    ingest_api._ingest_status.fail("test cleanup")


@pytest.mark.asyncio
async def test_ingest_upload_initializes_status_before_background_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polling immediately after upload should see running state and rejections."""

    temp_upload_root = tmp_path / "upload-temp"
    monkeypatch.setattr(
        ingest_api.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )
    ingest_api._ingest_status.complete({"documents": 1, "chunks": 1, "files": []})
    background = FakeBackgroundTasks()

    resp = await ingest_api.ingest_upload(
        background,
        folder_label="picked-folder",
        relative_paths=["skip.log"],
        files=[UploadFile(file=BytesIO(b"skip me"), filename="skip.log")],
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert resp == {"status": "started"}
    assert snapshot["state"] == "running"
    assert snapshot["folder_label"] == "picked-folder"
    assert snapshot["files"] == [
        {
            "file_path": "skip.log",
            "status": "failed",
            "chunks": 0,
            "error": "Unsupported file type",
        }
    ]
    assert len(background.tasks) == 1


@pytest.mark.asyncio
async def test_ingest_upload_records_unsafe_paths_before_background_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unsafe upload paths should become failed rows and never be written."""

    temp_upload_root = tmp_path / "upload-temp"
    monkeypatch.setattr(
        ingest_api.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )
    ingest_api._ingest_status.complete({"documents": 1, "chunks": 1, "files": []})
    background = FakeBackgroundTasks()

    resp = await ingest_api.ingest_upload(
        background,
        folder_label="picked-folder",
        relative_paths=[r"..\secret.md"],
        files=[UploadFile(file=BytesIO(b"# Secret"), filename="secret.md")],
    )

    snapshot = ingest_api._ingest_status.snapshot()
    assert resp == {"status": "started"}
    assert snapshot["files"] == [
        {
            "file_path": r"..\secret.md",
            "status": "failed",
            "chunks": 0,
            "error": "Unsafe file path",
        }
    ]
    assert len(background.tasks) == 1


@pytest.mark.asyncio
async def test_ingest_upload_removes_partial_file_after_size_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upload staging should not leave rejected partial files for ingestion."""
    import app.main as main_module

    temp_upload_root = tmp_path / "upload-temp"
    partial_file = temp_upload_root / "large.md"
    monkeypatch.setattr(
        ingest_api.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )

    def fail_after_partial_write(upload, destination: Path, max_bytes: int) -> None:
        destination.write_bytes(b"partial")
        raise ValueError("file too large")

    monkeypatch.setattr(ingest_api, "_save_upload_file", fail_after_partial_write)
    ingest_api._ingest_status.complete({"documents": 1, "chunks": 1, "files": []})

    resp = await ingest_api.ingest_upload(
        FakeBackgroundTasks(),
        folder_label="picked-folder",
        relative_paths=["large.md"],
        files=[UploadFile(file=BytesIO(b"x" * 20), filename="large.md")],
    )

    assert resp == {"status": "started"}
    assert not partial_file.exists()
    assert ingest_api._ingest_status.snapshot()["files"] == [
        {
            "file_path": "large.md",
            "status": "failed",
            "chunks": 0,
            "error": f"File exceeds {main_module.settings.max_upload_file_mb} MB limit",
        }
    ]


def test_ingest_upload_does_not_mislabel_other_value_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the explicit size-limit ValueError should become a file-size artifact."""
    import app.main as main_module

    temp_upload_root = tmp_path / "upload-temp"
    client = TestClient(main_module.app, raise_server_exceptions=False)
    monkeypatch.setattr(
        ingest_api.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )

    def fail_upload_save(upload, destination: Path, max_bytes: int) -> None:
        destination.write_bytes(b"partial")
        raise ValueError("embedded null byte")

    monkeypatch.setattr(ingest_api, "_save_upload_file", fail_upload_save)
    ingest_api._ingest_status.complete({"documents": 1, "chunks": 1, "files": []})

    resp = client.post(
        "/ingest/upload",
        data={"folder_label": "picked-folder", "relative_paths": "notes.md"},
        files=[
            (
                "files",
                ("notes.md", b"# Upload Notes", "text/markdown"),
            )
        ],
    )

    assert resp.status_code == 500
    assert not temp_upload_root.exists()
    assert ingest_api._ingest_status.snapshot()["state"] == "error"
    assert ingest_api._ingest_status.snapshot()["error"] == "Upload staging failed"


@pytest.mark.asyncio
async def test_ingest_upload_rejects_concurrent_job() -> None:
    """Folder uploads share the same single active ingest slot."""

    ingest_api._ingest_status.reset(state="running", folder_label="active")

    with pytest.raises(HTTPException) as exc_info:
        await ingest_api.ingest_upload(
            FakeBackgroundTasks(),
            folder_label="picked-folder",
            relative_paths=["notes.md"],
            files=[UploadFile(file=BytesIO(b"# Notes"), filename="notes.md")],
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "An ingestion job is already running"
    ingest_api._ingest_status.fail("test cleanup")


def test_safe_relative_path_rejects_empty_and_current_dir() -> None:
    """Upload paths must point to files, not the temp directory root."""
    from app.api.ingest import _safe_relative_path

    assert _safe_relative_path("") is None
    assert _safe_relative_path("   ") is None
    assert _safe_relative_path(".") is None


def test_safe_relative_path_rejects_windows_traversal() -> None:
    """Backslash traversal must be rejected before writing upload bytes."""
    from app.api.ingest import _safe_relative_path

    assert _safe_relative_path(r"C:\temp\note.md") is None
    assert _safe_relative_path(r"..\..\etc\passwd") is None
    assert _safe_relative_path(r"\root-relative.md") is None


def test_safe_relative_path_normalizes_windows_separators() -> None:
    """Safe Windows-style relative paths should stay inside the temp root."""
    from app.api.ingest import _safe_relative_path

    assert _safe_relative_path(r"folder\note.md") == Path("folder/note.md")


def test_cors_allows_localhost_and_loopback_dev_origins() -> None:
    """Vite dev ports and the compose frontend (:3000), via localhost or 127.0.0.1."""
    from starlette.middleware.cors import CORSMiddleware

    import app.main as main_module

    cors_middleware = next(
        middleware
        for middleware in main_module.app.user_middleware
        if middleware.cls is CORSMiddleware
    )

    assert cors_middleware.kwargs["allow_origins"] is main_module.settings.cors_origins
    assert set(main_module.settings.cors_origins) == {
        "http://localhost:5175",
        "http://127.0.0.1:5175",
        "http://localhost:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    }


def test_ingest_upload_cleans_temp_folder_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed upload write should not leak the temporary ingest directory."""
    import app.main as main_module

    temp_upload_root = tmp_path / "upload-temp"
    client = TestClient(main_module.app, raise_server_exceptions=False)
    monkeypatch.setattr(
        ingest_api.tempfile,
        "mkdtemp",
        lambda prefix: str(temp_upload_root),
    )

    def fail_upload_save(upload, destination: Path, max_bytes: int) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(ingest_api, "_save_upload_file", fail_upload_save)

    resp = client.post(
        "/ingest/upload",
        data={"folder_label": "picked-folder", "relative_paths": "notes.md"},
        files=[
            (
                "files",
                ("notes.md", b"# Upload Notes", "text/markdown"),
            )
        ],
    )

    assert resp.status_code == 500
    assert not temp_upload_root.exists()


def test_query_endpoint_returns_answer(
    require_ollama, seeded_db, client: TestClient
) -> None:
    """POST /query returns an answer string and source citations."""
    resp = client.post(
        "/query", json={"question": "What are Sat's skills?", "top_k": 5}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert "answer" in body and isinstance(body["answer"], str)
    assert "sources" in body and isinstance(body["sources"], list)


def test_query_greeting_returns_conversational_reply(client: TestClient) -> None:
    """Small talk should be fast and not require document retrieval."""
    resp = client.post("/query", json={"question": "hi there"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "Hi, how can I help you?"
    assert body["sources"] == []


def test_query_retrieval_text_uses_question_only_without_hints() -> None:
    """Simple standalone questions should stay clean for embedding retrieval."""
    from app.models.schemas import QueryRequest
    from app.services.rag_service import _build_retrieval_query

    req = QueryRequest(question="What is Sat building?")

    retrieval_query = _build_retrieval_query(req.question)

    assert retrieval_query == "What is Sat building?"


def test_query_retrieval_text_uses_question_only_with_hints() -> None:
    """Artifact and chat hints should not dilute the embedded question text."""
    from app.models.schemas import QueryRequest
    from app.services.rag_service import _build_retrieval_query

    req = QueryRequest(
        question="who is that person?",
        conversation_context="User was looking at an OT FCA report.",
        artifact_files=["Kian Shivanna's OT FCA report.pdf"],
    )

    retrieval_query = _build_retrieval_query(req.question)

    assert retrieval_query == "who is that person?"


@pytest.mark.parametrize("question", ["", "   "])
def test_query_request_rejects_blank_questions(question: str) -> None:
    """Blank questions should fail validation before embeddings or retrieval."""
    from pydantic import ValidationError

    from app.models.schemas import QueryRequest

    with pytest.raises(ValidationError):
        QueryRequest(question=question)


def test_query_uses_explicit_top_k_when_mode_omitted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy callers can still set top_k without also sending mode."""

    observed: dict[str, int] = {}

    class FakeRetrievalService:
        async def retrieve(
            self,
            question: str,
            top_k: int,
            namespace: str | None = None,
            file_paths: list[str] | None = None,
        ) -> list[Document]:
            observed["top_k"] = top_k
            return [
                Document(
                    page_content="Sat works on Personal Copilot.",
                    metadata={
                        "file_path": "notes.md",
                        "page_number": 1,
                        "chunk_index": 0,
                        "score": 0.99,
                    },
                )
            ]

    class FakeChatOllama:
        def __init__(self, **kwargs) -> None:
            pass

        async def ainvoke(self, messages):
            return type(
                "FakeResponse",
                (),
                {"content": "Sat works on Personal Copilot."},
            )()

    monkeypatch.setattr(query_api, "RetrievalService", FakeRetrievalService)
    monkeypatch.setattr(query_api, "ChatOllama", FakeChatOllama)

    resp = client.post("/query", json={"question": "What project?", "top_k": 3})

    assert resp.status_code == 200
    assert observed["top_k"] == 3


def test_query_returns_503_when_ollama_generation_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generation failures should surface as service-unavailable responses."""

    class FakeRetrievalService:
        async def retrieve(
            self,
            question: str,
            top_k: int,
            namespace: str | None = None,
            file_paths: list[str] | None = None,
        ) -> list[Document]:
            return [
                Document(
                    page_content="Sat works on Personal Copilot.",
                    metadata={
                        "file_path": "notes.md",
                        "page_number": 1,
                        "chunk_index": 0,
                        "score": 0.99,
                    },
                )
            ]

    class BrokenChatOllama:
        def __init__(self, **kwargs) -> None:
            pass

        async def ainvoke(self, messages):
            raise ConnectionError("ollama down")

    monkeypatch.setattr(query_api, "RetrievalService", FakeRetrievalService)
    monkeypatch.setattr(query_api, "ChatOllama", BrokenChatOllama)

    resp = client.post("/query", json={"question": "What project?"})

    assert resp.status_code == 503
    assert resp.json()["detail"] == (
        "The local AI model service is currently unavailable. "
        "Please ensure Ollama is running."
    )


def test_query_returns_503_when_retrieval_embedding_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Embedding/retrieval failures should not leak as 500 responses."""

    class BrokenRetrievalService:
        async def retrieve(
            self,
            question: str,
            top_k: int,
            namespace: str | None = None,
            file_paths: list[str] | None = None,
        ) -> list[Document]:
            raise ConnectionError("ollama down during embedding")

    monkeypatch.setattr(query_api, "RetrievalService", BrokenRetrievalService)

    resp = client.post("/query", json={"question": "What project?"})

    assert resp.status_code == 503
    assert resp.json()["detail"] == (
        "The local AI model service is currently unavailable. "
        "Please ensure Ollama is running."
    )


@pytest.mark.asyncio
async def test_ingest_upload_rejects_bad_chunk_settings() -> None:
    """Invalid upload chunk settings should fail synchronously with 400."""

    background = FakeBackgroundTasks()
    ingest_api._ingest_status.complete({"documents": 0, "chunks": 0, "files": []})

    with pytest.raises(HTTPException) as exc_info:
        await ingest_api.ingest_upload(
            background,
            folder_label="picked-folder",
            relative_paths=["notes.md"],
            files=[UploadFile(file=BytesIO(b"# Notes"), filename="notes.md")],
            chunk_size=100,
            chunk_overlap=100,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "chunk_overlap must be smaller than chunk_size"
    assert background.tasks == []
    assert ingest_api._ingest_status.snapshot()["state"] == "done"


def test_query_uses_mode_top_k_when_mode_present(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current UI mode should drive top_k even when top_k is also sent."""

    observed: dict[str, int] = {}

    class FakeRetrievalService:
        async def retrieve(
            self,
            question: str,
            top_k: int,
            namespace: str | None = None,
            file_paths: list[str] | None = None,
        ) -> list[Document]:
            observed["top_k"] = top_k
            return []

    monkeypatch.setattr(query_api, "RetrievalService", FakeRetrievalService)

    resp = client.post(
        "/query",
        json={"question": "What project?", "mode": "fast", "top_k": 50},
    )

    assert resp.status_code == 200
    assert observed["top_k"] == 5


def test_query_prioritizes_current_artifacts_then_keeps_global_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current-chat files should rank first without excluding stored chunks."""

    observed: list[dict] = []

    class FakeRetrievalService:
        async def retrieve(
            self,
            question: str,
            top_k: int,
            namespace: str | None = None,
            file_paths: list[str] | None = None,
        ) -> list[Document]:
            observed.append(
                {"question": question, "top_k": top_k, "file_paths": file_paths}
            )
            if file_paths:
                return [
                    Document(
                        page_content="Kian Shivanna is the person in the report.",
                        metadata={
                            "file_path": "Kian Shivanna's OT FCA report.pdf",
                            "page_number": 1,
                            "chunk_index": 0,
                            "score": 0.88,
                        },
                    )
                ]
            return [
                Document(
                    page_content="Older stored profile context.",
                    metadata={
                        "file_path": "older/profile.md",
                        "page_number": 1,
                        "chunk_index": 0,
                        "score": 0.92,
                    },
                ),
                Document(
                    page_content="Another stored chunk.",
                    metadata={
                        "file_path": "older/notes.md",
                        "page_number": 1,
                        "chunk_index": 0,
                        "score": 0.86,
                    },
                ),
            ]

    class FakeChatOllama:
        def __init__(self, **kwargs) -> None:
            pass

        async def ainvoke(self, messages):
            return type(
                "FakeResponse",
                (),
                {"content": "Kian Shivanna is the person in the report."},
            )()

    monkeypatch.setattr(query_api, "RetrievalService", FakeRetrievalService)
    monkeypatch.setattr(query_api, "ChatOllama", FakeChatOllama)

    resp = client.post(
        "/query",
        json={
            "question": "who is that person?",
            "top_k": 2,
            "conversation_context": "We just ingested the OT FCA report.",
            "artifact_files": ["Kian Shivanna's OT FCA report.pdf"],
        },
    )

    assert resp.status_code == 200
    assert observed == [
        {
            "question": "who is that person?",
            "top_k": 2,
            "file_paths": ["Kian Shivanna's OT FCA report.pdf"],
        },
        {"question": "who is that person?", "top_k": 6, "file_paths": None},
    ]
    sources = resp.json()["sources"]
    assert [source["file_path"] for source in sources] == [
        "Kian Shivanna's OT FCA report.pdf",
        "older/profile.md",
    ]


def test_query_includes_conversation_context_as_non_authoritative_prompt_hint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Conversation context should resolve references without entering embeddings."""

    observed: dict[str, str] = {}

    class FakeRetrievalService:
        async def retrieve(
            self,
            question: str,
            top_k: int,
            namespace: str | None = None,
            file_paths: list[str] | None = None,
        ) -> list[Document]:
            observed["retrieval_query"] = question
            return [
                Document(
                    page_content="Kian Shivanna is the person in the report.",
                    metadata={
                        "file_path": "report.md",
                        "page_number": 1,
                        "chunk_index": 0,
                        "score": 0.95,
                    },
                )
            ]

    class FakeChatOllama:
        def __init__(self, **kwargs) -> None:
            pass

        async def ainvoke(self, messages):
            observed["user_prompt"] = str(messages[1].content)
            return type(
                "FakeResponse",
                (),
                {"content": "Kian Shivanna is the person in the report."},
            )()

    monkeypatch.setattr(query_api, "RetrievalService", FakeRetrievalService)
    monkeypatch.setattr(query_api, "ChatOllama", FakeChatOllama)

    resp = client.post(
        "/query",
        json={
            "question": "who is that person?",
            "conversation_context": "user: I am reading the OT FCA report.",
        },
    )

    assert resp.status_code == 200
    assert observed["retrieval_query"] == "who is that person?"
    assert "Conversation context" in observed["user_prompt"]
    assert "OT FCA report" in observed["user_prompt"]
    assert "not authoritative" in observed["user_prompt"]


def test_merge_current_artifacts_yields_to_much_stronger_global_match() -> None:
    """A weak current-file chunk should not outrank a much stronger global hit."""
    from app.services.rag_service import _merge_current_artifact_results

    current = Document(
        page_content="Weak current artifact match.",
        metadata={
            "file_path": "current.md",
            "page_number": 1,
            "chunk_index": 0,
            "score": 0.51,
        },
    )
    global_doc = Document(
        page_content="Strong global match.",
        metadata={
            "file_path": "global.md",
            "page_number": 1,
            "chunk_index": 0,
            "score": 0.99,
        },
    )

    merged = _merge_current_artifact_results([current], [global_doc], limit=2)

    assert [doc.metadata["file_path"] for doc in merged] == [
        "global.md",
        "current.md",
    ]


def test_query_grounded_answer(require_ollama, seeded_db, client: TestClient) -> None:
    """A question the seeded vault answers gets a real answer plus citations.

    Asks about skills (stated verbatim in ``sat-profile.md``). An earlier
    version asked for Sat's "current project", which the seed never states;
    the model correctly refused, and the test only passed because refusals
    used to carry citations (#13). Asserting a non-refusal keeps it honest.
    """
    from app.services.rag_service import REFUSAL

    resp = client.post(
        "/query", json={"question": "What are Sat's skills?", "top_k": 5}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"].strip() != REFUSAL
    assert len(body["sources"]) >= 1
    assert any(
        s.get("file_path", "").endswith((".md", ".pdf")) for s in body["sources"]
    )


def test_query_unknown_returns_not_found_message(
    require_ollama, seeded_db, client: TestClient
) -> None:
    """An off-topic question must trigger the strict-grounding refusal."""
    resp = client.post(
        "/query",
        json={
            "question": "What is the capital of the planet Zog in galaxy Andromeda-7?",
            "top_k": 5,
        },
    )

    assert resp.status_code == 200
    answer = resp.json()["answer"].lower()
    assert "i don't have that information in your documents" in answer
