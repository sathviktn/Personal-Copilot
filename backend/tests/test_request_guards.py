"""Request guards in front of every route: Host, Origin and upload size.

Three findings from the threat model (``docs/security.md``) are closed by
middleware that runs before any route, so a refused request can never start
a job, claim the ingest slot or write a temp file:

* S1 / #98 — an unsafe-method request (POST/PUT/PATCH/DELETE) whose
  ``Origin`` is present and not in ``CORS_ORIGINS`` gets 403. CORS only stops
  a foreign page *reading* the answer; this stops it *sending* the write.
* S2 / #99 — a ``Host`` outside ``ALLOWED_HOSTS`` gets 400, which defeats DNS
  rebinding (the rebound page sends its own hostname as ``Host``).
* S4 / #101 — ``POST /ingest/upload`` over ``MAX_UPLOAD_TOTAL_MB`` (whole
  request body) or ``MAX_UPLOAD_FILES`` gets 413, before staging.

None of these tests needs Postgres or Ollama: the job functions are
replaced with recorders and the routes used here answer from process state.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.api.ingest as ingest_api
import app.api.wiki as wiki_api
from app.core.config import Settings, settings
from app.main import app

FOREIGN_ORIGIN = "https://evil.example"
VITE_ORIGIN = "http://localhost:5175"
COMPOSE_ORIGIN = "http://localhost:3000"
ADMIN_HEADER = "X-Admin-Token"
# A 24+ character admin credential for these tests only (not a real one).
ADMIN_VALUE = "guard-test-admin-value-0123456789"
DEFAULT_HOSTS = Settings.model_fields["allowed_hosts"].default
MIB = 1024 * 1024


@pytest.fixture
def client() -> TestClient:
    """App client without lifespan (no DB bootstrap) on an allowed host."""
    return TestClient(app, base_url="http://localhost:8000")


@pytest.fixture(autouse=True)
def _idle_jobs() -> Iterator[None]:
    """Every test starts and ends with no ingest or wiki job running."""
    ingest_api._ingest_status.reset()
    wiki_api._wiki_status.reset()
    yield
    ingest_api._ingest_status.reset()
    wiki_api._wiki_status.reset()


@pytest.fixture
def job_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Record job starts instead of running them; temp dirs land in tmp_path.

    Returns a list that gains ``"wiki"`` when a wiki compile is scheduled,
    ``"upload"`` when an upload ingest is scheduled and ``"mkdtemp"`` when
    upload staging creates its temp folder.
    """
    calls: list[str] = []

    async def fake_wiki(**_: object) -> None:
        calls.append("wiki")

    async def fake_upload(folder_path: str, *_: object) -> None:
        calls.append("upload")

    def fake_mkdtemp(prefix: str) -> str:
        calls.append("mkdtemp")
        folder = tmp_path / f"{prefix}{len(calls)}"
        folder.mkdir()
        return str(folder)

    monkeypatch.setattr(wiki_api, "_run_wiki_compile", fake_wiki)
    monkeypatch.setattr(ingest_api, "_run_uploaded_ingest", fake_upload)
    monkeypatch.setattr(ingest_api.tempfile, "mkdtemp", fake_mkdtemp)
    return calls


def _upload_files(count: int, size: int = 16) -> list[tuple[str, tuple]]:
    """Build ``count`` multipart file parts of ``size`` bytes each."""
    return [
        ("files", (f"note-{i}.md", b"x" * size, "text/markdown")) for i in range(count)
    ]


def _upload_form(count: int) -> dict[str, object]:
    """Form fields pairing each uploaded file with its relative path."""
    return {
        "folder_label": "picked-folder",
        "relative_paths": [f"note-{i}.md" for i in range(count)],
    }


# ---------------------------------------------------------------------------
# #98 — cross-origin writes
# ---------------------------------------------------------------------------


def test_foreign_origin_bodyless_post_is_refused_before_the_job(
    client: TestClient, job_calls: list[str]
) -> None:
    """A foreign page's ``POST /wiki/compile`` gets 403 and starts nothing."""
    resp = client.post("/wiki/compile", headers={"Origin": FOREIGN_ORIGIN})

    assert resp.status_code == 403
    assert "origin" in resp.json()["detail"].lower()
    assert job_calls == []
    assert wiki_api._wiki_status["state"] != "running"


def test_foreign_origin_multipart_upload_is_refused_before_staging(
    client: TestClient, job_calls: list[str]
) -> None:
    """The corpus-poisoning upload gets 403: no temp dir, no ingest, slot free."""
    resp = client.post(
        "/ingest/upload",
        headers={"Origin": FOREIGN_ORIGIN},
        data=_upload_form(1),
        files=_upload_files(1),
    )

    assert resp.status_code == 403
    assert job_calls == []
    assert ingest_api._ingest_status["state"] == "idle"


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_every_unsafe_method_is_checked(client: TestClient, method: str) -> None:
    """PUT, PATCH and DELETE are refused like POST, before routing."""
    resp = client.request(
        method, "/conversations/does-not-matter", headers={"Origin": FOREIGN_ORIGIN}
    )

    assert resp.status_code == 403


def test_null_origin_counts_as_foreign(
    client: TestClient, job_calls: list[str]
) -> None:
    """``Origin: null`` (sandboxed frames, some redirects) is refused."""
    resp = client.post("/wiki/compile", headers={"Origin": "null"})

    assert resp.status_code == 403
    assert job_calls == []


def test_null_origin_is_refused_even_when_listed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """Listing ``null`` cannot open the door: any sandboxed page sends it."""
    monkeypatch.setattr(settings, "cors_origins", [*settings.cors_origins, "null"])

    resp = client.post("/wiki/compile", headers={"Origin": "null"})

    assert resp.status_code == 403


@pytest.mark.parametrize("origin", [VITE_ORIGIN, COMPOSE_ORIGIN])
def test_default_frontend_origins_can_write(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    job_calls: list[str],
    origin: str,
) -> None:
    """The Vite and Compose frontends pass with the built-in defaults."""
    monkeypatch.setattr(
        settings, "cors_origins", Settings.model_fields["cors_origins"].default
    )

    resp = client.post("/wiki/compile", headers={"Origin": origin})

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == origin
    assert job_calls == ["wiki"]


def test_request_without_origin_passes(
    client: TestClient, job_calls: list[str]
) -> None:
    """curl, tests and same-origin tools send no ``Origin`` and are unchanged."""
    resp = client.post("/wiki/compile")

    assert resp.status_code == 200
    assert job_calls == ["wiki"]


def test_origin_comparison_is_exact(client: TestClient, job_calls: list[str]) -> None:
    """A look-alike (other port, trailing slash, other case) is foreign."""
    for origin in (
        "http://localhost:5176",
        f"{VITE_ORIGIN}/",
        "http://LOCALHOST:5175",
        "https://localhost:5175",
    ):
        resp = client.post("/wiki/compile", headers={"Origin": origin})
        assert resp.status_code == 403, origin
    assert job_calls == []


def test_safe_methods_from_a_foreign_origin_are_not_refused(
    client: TestClient,
) -> None:
    """Reads stay CORS's job: a GET is answered, just without a CORS grant."""
    resp = client.get("/ingest/status", headers={"Origin": FOREIGN_ORIGIN})

    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers


def test_preflight_from_an_allowed_origin_still_works(client: TestClient) -> None:
    """``OPTIONS`` is not an unsafe method; CORS answers the admin preflight."""
    resp = client.options(
        "/admin/reset",
        headers={
            "Origin": COMPOSE_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-admin-token",
        },
    )

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == COMPOSE_ORIGIN


def test_admin_call_from_an_allowed_origin_reaches_the_route(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The admin page's token call passes; the route's own 409 comes back.

    An ingest is marked running so ``POST /admin/reset`` answers 409 without
    touching the database: proof the request got past the guard.
    """
    monkeypatch.setattr(settings, "admin_api_enabled", True)
    monkeypatch.setattr(settings, "admin_api_token", ADMIN_VALUE)
    ingest_api._ingest_status.reset(state="running", folder_label="busy")

    allowed = client.post(
        "/admin/reset", headers={"Origin": COMPOSE_ORIGIN, ADMIN_HEADER: ADMIN_VALUE}
    )
    foreign = client.post(
        "/admin/reset", headers={"Origin": FOREIGN_ORIGIN, ADMIN_HEADER: ADMIN_VALUE}
    )

    assert allowed.status_code == 409
    assert foreign.status_code == 403


@pytest.mark.parametrize(
    "path", ["/gmail/auth/callback", "/google-drive/auth/callback"]
)
def test_oauth_callbacks_are_gets_and_unaffected(client: TestClient, path: str) -> None:
    """Google redirects back with a GET; the origin guard never sees it."""
    resp = client.get(path, headers={"Origin": FOREIGN_ORIGIN})

    assert resp.status_code != 403


# ---------------------------------------------------------------------------
# #99 — Host validation (DNS rebinding)
# ---------------------------------------------------------------------------


@pytest.fixture
def production_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the shipped ``ALLOWED_HOSTS`` default, not the suite's wider list."""
    monkeypatch.setattr(settings, "allowed_hosts", list(DEFAULT_HOSTS))


def test_allowed_hosts_default() -> None:
    """Loopback names only (#258); no test host and no Compose service name.

    Nothing calls the API as ``backend``: nginx serves files and never
    proxies the API, and the browser calls ``localhost:8000`` directly.
    """
    assert DEFAULT_HOSTS == ["localhost", "127.0.0.1", "[::1]"]


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "localhost:8000",
        "127.0.0.1:8000",
        "[::1]:8000",
        "[::1]",
        "LOCALHOST:5175",
    ],
)
def test_allowed_hosts_pass_on_any_port(
    client: TestClient, production_hosts: None, host: str
) -> None:
    """Ports never matter; the Vite proxy forwards ``localhost:5175`` as is."""
    resp = client.get("/ingest/status", headers={"Host": host})

    assert resp.status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:8000",
        "localhost.evil.example",
        "127.0.0.2",
        "backend:8000",
        "",
    ],
)
def test_foreign_host_gets_400(
    client: TestClient, production_hosts: None, host: str
) -> None:
    """A rebound hostname cannot read anything, not even a GET."""
    resp = client.get("/ingest/status", headers={"Host": host})

    assert resp.status_code == 400


def test_wildcard_host_allows_any(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``["*"]`` switches the check off (documented escape hatch)."""
    monkeypatch.setattr(settings, "allowed_hosts", ["*"])

    resp = client.get("/ingest/status", headers={"Host": "evil.example"})

    assert resp.status_code == 200


def test_host_is_checked_before_origin(
    client: TestClient, production_hosts: None, job_calls: list[str]
) -> None:
    """Host runs first: a rebound request is 400 whatever its Origin says."""
    resp = client.post(
        "/wiki/compile", headers={"Host": "evil.example", "Origin": FOREIGN_ORIGIN}
    )

    assert resp.status_code == 400
    assert job_calls == []


def test_allowed_hosts_setting_reads_a_json_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ALLOWED_HOSTS`` is a JSON list like ``CORS_ORIGINS``."""
    monkeypatch.setenv("ALLOWED_HOSTS", '["localhost", "copilot.test"]')

    assert Settings().allowed_hosts == ["localhost", "copilot.test"]


# ---------------------------------------------------------------------------
# #101 — upload caps
# ---------------------------------------------------------------------------


def test_upload_cap_defaults() -> None:
    """Defaults fit a normal notes folder; the per-file cap is unchanged."""
    fields = Settings.model_fields
    assert fields["max_upload_files"].default == 1000
    assert fields["max_upload_total_mb"].default == 200
    assert fields["max_upload_file_mb"].default == 10


def test_too_many_files_is_413_before_staging(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """Over ``MAX_UPLOAD_FILES``: 413, no temp dir, ingest status not running."""
    monkeypatch.setattr(settings, "max_upload_files", 2)

    resp = client.post("/ingest/upload", data=_upload_form(3), files=_upload_files(3))

    assert resp.status_code == 413
    detail = resp.json()["detail"]
    assert "3 files" in detail and "2" in detail
    assert job_calls == []
    assert ingest_api._ingest_status["state"] == "idle"


def test_file_count_at_the_limit_is_accepted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """Exactly ``MAX_UPLOAD_FILES`` files is fine."""
    monkeypatch.setattr(settings, "max_upload_files", 2)

    resp = client.post("/ingest/upload", data=_upload_form(2), files=_upload_files(2))

    assert resp.status_code == 200
    assert job_calls == ["mkdtemp", "upload"]


def test_count_cap_is_ours_not_the_form_parsers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """Above the parser's old 1,000-part default the answer is still our 413."""
    monkeypatch.setattr(settings, "max_upload_files", 1000)

    resp = client.post(
        "/ingest/upload", data=_upload_form(1001), files=_upload_files(1001, size=1)
    )

    assert resp.status_code == 413
    assert job_calls == []


def test_oversized_request_is_413_from_content_length(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """Over ``MAX_UPLOAD_TOTAL_MB``: refused on the header, before any body read."""
    monkeypatch.setattr(settings, "max_upload_total_mb", 1)

    resp = client.post(
        "/ingest/upload",
        data=_upload_form(2),
        files=_upload_files(2, size=MIB // 2 + 1),
    )

    assert resp.status_code == 413
    assert "1 MB" in resp.json()["detail"]
    assert job_calls == []
    assert ingest_api._ingest_status["state"] == "idle"


def test_oversized_chunked_request_is_413_while_reading(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """No ``Content-Length`` (chunked): bytes are counted and cut off at the cap."""
    monkeypatch.setattr(settings, "max_upload_total_mb", 1)
    boundary = "guardboundary"
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="files"; filename="big.md"\r\n'
        "Content-Type: text/markdown\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()

    def body() -> Iterator[bytes]:
        yield head
        for _ in range(3):
            yield b"x" * (MIB // 2)
        yield tail

    resp = client.post(
        "/ingest/upload",
        content=body(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    assert resp.status_code == 413
    assert job_calls == []
    assert ingest_api._ingest_status["state"] == "idle"


def test_total_cap_applies_only_to_the_upload_route(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other routes keep their own handling; the upload cap is not global."""
    monkeypatch.setattr(settings, "max_upload_total_mb", 1)

    resp = client.post(
        "/conversations/x/messages",
        content=b"x" * (MIB + 1),
        headers={"Content-Type": "application/json"},
    )

    assert resp.status_code != 413


def test_413_reaches_an_allowed_cross_origin_frontend(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job_calls: list[str]
) -> None:
    """The Compose UI calls cross-origin, so the 413 must carry CORS headers.

    Without them the browser hides the body and the user sees a bare
    network error instead of the sentence that says what to do.
    """
    monkeypatch.setattr(settings, "max_upload_total_mb", 1)

    resp = client.post(
        "/ingest/upload",
        headers={"Origin": COMPOSE_ORIGIN},
        data=_upload_form(1),
        files=_upload_files(1, size=MIB + 1),
    )

    assert resp.status_code == 413
    assert resp.headers["access-control-allow-origin"] == COMPOSE_ORIGIN


def test_foreign_origin_is_refused_before_the_size_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Origin runs before the upload cap: a foreign page learns nothing more."""
    monkeypatch.setattr(settings, "max_upload_total_mb", 1)

    resp = client.post(
        "/ingest/upload",
        headers={"Origin": FOREIGN_ORIGIN},
        data=_upload_form(1),
        files=_upload_files(1, size=MIB + 1),
    )

    assert resp.status_code == 403
