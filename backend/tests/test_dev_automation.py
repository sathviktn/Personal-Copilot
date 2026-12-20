"""Tests for the repository-level local development automation.

The dev scripts are intentionally covered by backend pytest because they are
the repo's canonical pre-flight gates. Backend and frontend run separately so
their logs never interleave in a single terminal.
"""

import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DEV_SCRIPT = REPO_ROOT / "scripts" / "dev-backend.sh"
FRONTEND_DEV_SCRIPT = REPO_ROOT / "scripts" / "dev-frontend.sh"
MAKEFILE = REPO_ROOT / "Makefile"
BACKEND_MAKEFILE = REPO_ROOT / "backend" / "Makefile"
BACKEND_PYPROJECT = REPO_ROOT / "backend" / "pyproject.toml"
FRONTEND_MAKEFILE = REPO_ROOT / "frontend" / "Makefile"
FRONTEND_CLIENT = REPO_ROOT / "frontend" / "src" / "api" / "client.ts"
FRONTEND_SETTINGS_PAGE = (
    REPO_ROOT / "frontend" / "src" / "components" / "SettingsPage.tsx"
)
FRONTEND_INGEST_PANEL = (
    REPO_ROOT / "frontend" / "src" / "components" / "IngestPanel.tsx"
)
FRONTEND_PACKAGE = REPO_ROOT / "frontend" / "package.json"
FRONTEND_CSS = REPO_ROOT / "frontend" / "src" / "index.css"
DOCKER_COMPOSE = REPO_ROOT / "infra" / "docker" / "docker-compose.yml"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"
AGENTS_MD = REPO_ROOT / "AGENTS.md"


def test_dev_scripts_exist_and_have_valid_shell_syntax() -> None:
    """Backend/frontend dev runners exist, are executable, and parse as Bash."""
    for script in (BACKEND_DEV_SCRIPT, FRONTEND_DEV_SCRIPT):
        assert script.exists()
        assert script.stat().st_mode & stat.S_IXUSR

        result = subprocess.run(
            ["bash", "-n", str(script)],
            check=False,
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0, result.stderr


def test_backend_dev_script_gates_server_startup_on_checks() -> None:
    """Backend script runs DB/Ollama checks and tests before FastAPI starts."""
    script = BACKEND_DEV_SCRIPT.read_text()
    backend_test = script.index("uv run pytest tests/ -v")
    backend_start = script.index("uv run uvicorn app.main:app --reload")

    assert 'log "postgres"' in script
    assert 'log "ollama"' in script
    assert "uv run ruff check ." in script
    assert backend_test < backend_start


def test_frontend_dev_script_gates_server_startup_on_checks() -> None:
    """Frontend script runs lint/typecheck/build before Vite starts."""
    script = FRONTEND_DEV_SCRIPT.read_text()
    frontend_build = script.index("npm run build")
    frontend_start = script.index("npm run dev")

    assert 'log "install"' in script
    assert "npm run lint" in script
    assert "npm run typecheck" in script
    assert frontend_build < frontend_start


def test_make_dev_targets_are_split_by_process() -> None:
    """`make dev-be` and `make dev-fe` keep process logs separated."""
    makefile = MAKEFILE.read_text()

    assert ".PHONY:" in makefile and "dev-be" in makefile and "dev-fe" in makefile
    assert "./scripts/dev-backend.sh" in makefile
    assert "./scripts/dev-frontend.sh" in makefile


def test_folder_local_make_dev_targets_delegate_to_matching_process() -> None:
    """`make dev` inside backend/frontend starts only that process."""
    backend_makefile = BACKEND_MAKEFILE.read_text()
    frontend_makefile = FRONTEND_MAKEFILE.read_text()

    assert ".PHONY:" in backend_makefile and "dev" in backend_makefile
    assert "../scripts/dev-backend.sh" in backend_makefile
    assert "../scripts/dev-frontend.sh" not in backend_makefile

    assert ".PHONY:" in frontend_makefile and "dev" in frontend_makefile
    assert "../scripts/dev-frontend.sh" in frontend_makefile
    assert "../scripts/dev-backend.sh" not in frontend_makefile


def test_frontend_api_base_url_strips_trailing_slashes() -> None:
    """VITE_API_URL with a trailing slash must not produce double-slash paths."""
    client = FRONTEND_CLIENT.read_text()

    assert ".replace(" in client
    assert r"/\/+$/" in client
    assert '""' in client


def test_frontend_request_merges_default_and_custom_headers() -> None:
    """Custom fetch headers must not drop the default JSON content type."""
    client = FRONTEND_CLIENT.read_text()

    assert "new Headers(init?.headers)" in client
    assert 'h.has("content-type")' in client
    assert 'h.set("content-type", "application/json")' in client


def test_frontend_ingest_poll_timer_uses_browser_timer_type() -> None:
    """Polling refs should not depend on Node's Timeout return type."""
    panel = (
        REPO_ROOT / "frontend" / "src" / "components" / "IngestPanel.tsx"
    ).read_text()

    assert "useRef<number | null>(null)" in panel
    assert "ReturnType<typeof setTimeout>" not in panel


def test_frontend_client_handles_non_json_error_bodies() -> None:
    """Proxy HTML/text failures should surface as ApiError detail, not SyntaxError."""
    client = FRONTEND_CLIENT.read_text()

    assert "function parseResponseBody" in client
    assert "try {" in client and "JSON.parse(text)" in client
    assert "catch {" in client
    assert "detail: text" in client
    assert "const body = parseResponseBody(text)" in client


def test_query_response_requires_retrieval_metadata_contract() -> None:
    """Ranking must rely on RetrievalService's required metadata keys."""
    rag_service = (
        REPO_ROOT / "backend" / "app" / "services" / "rag_service.py"
    ).read_text()

    assert 'doc.metadata["file_path"]' in rag_service
    assert 'doc.metadata.get("score", 0)' not in rag_service


def test_ingest_folder_scans_files_off_event_loop() -> None:
    """Synchronous directory traversal should run in a worker thread."""
    ingestion = (
        REPO_ROOT / "backend" / "app" / "services" / "ingestion.py"
    ).read_text()

    assert "files = await asyncio.to_thread(" in ingestion
    assert "list(connector.iter_supported_files())" not in ingestion


def test_google_drive_pdf_writes_run_off_event_loop() -> None:
    """Drive PDF temp writes should not block the async event loop."""
    connector = (
        REPO_ROOT / "backend" / "app" / "connectors" / "google_drive.py"
    ).read_text()

    assert "def write_temp()" in connector
    assert "temp_path = await asyncio.to_thread(write_temp)" in connector


def test_wiki_compile_reads_raw_chunks_in_file_order() -> None:
    """Wiki compilation must reconstruct raw files in deterministic chunk order."""
    wiki_api = (REPO_ROOT / "backend" / "app" / "api" / "wiki.py").read_text()

    assert ".order_by(ChunkRecord.file_path, ChunkRecord.chunk_index)" in wiki_api


def test_path_relativity_uses_python311_helper() -> None:
    """Project targets Python 3.11, so path relativity can use the native API."""
    watcher_api = (REPO_ROOT / "backend" / "app" / "api" / "watcher.py").read_text()

    assert "return path.is_relative_to(parent)" in watcher_api
    assert "path.relative_to(parent)" not in watcher_api


def test_watcher_polling_scans_files_off_event_loop() -> None:
    """Watcher polling should run blocking filesystem scans in a worker thread."""
    watcher = (REPO_ROOT / "backend" / "app" / "services" / "watcher.py").read_text()

    assert "current = await asyncio.to_thread(self._scan_files)" in watcher
    assert "def _scan_files(self) -> dict[Path, float]:" in watcher


def test_watcher_file_scan_prunes_hidden_directories() -> None:
    """Watcher scans should avoid descending into hidden directories."""
    watcher = (REPO_ROOT / "backend" / "app" / "services" / "watcher.py").read_text()

    assert "os.walk(self.folder_path, onerror=raise_walk_error)" in watcher
    assert "dirs[:] =" in watcher
    assert '.rglob("*")' not in watcher


def test_watcher_file_scan_avoids_redundant_exists_per_file() -> None:
    """Supported watcher files can rely on stat failure instead of exists checks."""
    watcher = (REPO_ROOT / "backend" / "app" / "services" / "watcher.py").read_text()

    assert "mtimes[path] = path.stat().st_mtime" in watcher
    assert "if path.exists():" not in watcher


def test_watcher_ingest_checks_path_existence_off_event_loop() -> None:
    """Watcher ingest should not block FastAPI's event loop on file stat calls."""
    watcher_api = (REPO_ROOT / "backend" / "app" / "api" / "watcher.py").read_text()

    assert "path_exists = await asyncio.to_thread(path.exists)" in watcher_api
    assert "if path.exists():" not in watcher_api


def test_docker_compose_maps_host_docker_internal_on_linux() -> None:
    """Linux containers need host-gateway for host Ollama compatibility."""
    compose = DOCKER_COMPOSE.read_text()

    assert "extra_hosts:" in compose
    assert '"host.docker.internal:host-gateway"' in compose


def test_docker_compose_persists_google_drive_token_in_workspace_mount() -> None:
    """Docker should override the local-safe token default to the mounted volume."""
    compose = DOCKER_COMPOSE.read_text()

    assert "GOOGLE_DRIVE_TOKEN_PATH: /workspace/.google-drive-token.json" in compose
    assert "- ../../workspace:/workspace" in compose


def test_agents_env_example_uses_local_ollama_llm_defaults() -> None:
    """Repository instructions must match the local-first Ollama stack.

    CLAUDE.md is the single source of truth for agent guidance;
    AGENTS.md must stay a pointer so the two can never drift again.
    """
    claude = CLAUDE_MD.read_text()

    assert "LLM_MODEL=qwen3.5:9b" in claude  # the measured default (#304)
    # A real, strict setting again since ADR-011 (#308); dropped in #255
    # while no setting read it.
    assert "LLM_PROVIDER=ollama" in claude
    assert "LLM_BASE_URL=" in claude
    assert "LLM_PROVIDER=openai" not in claude.replace("openai_compatible", "")
    assert "OPENAI_API_KEY=sk-..." not in claude
    assert "LLM_MODEL=gpt-4o-mini" not in claude

    agents = AGENTS_MD.read_text()
    assert "CLAUDE.md" in agents


def test_frontend_settings_keep_overlap_below_chunk_size() -> None:
    """Saved chunk overlap must be clamped below the effective chunk size.

    Since #160 the effective size is the override or the server default;
    the behaviour itself is covered by SettingsPage.test.tsx.
    """
    settings_page = FRONTEND_SETTINGS_PAGE.read_text()

    clamp = "Math.min(CHUNK_OVERLAP_MAX, effectiveSize - CHUNK_OVERLAP_GAP)"
    assert clamp in settings_page


def test_frontend_markdown_typography_plugin_is_configured() -> None:
    """`prose` classes require the Tailwind typography plugin dependency + CSS hook."""
    package_json = FRONTEND_PACKAGE.read_text()
    index_css = FRONTEND_CSS.read_text()

    assert '"@tailwindcss/typography"' in package_json
    assert '@plugin "@tailwindcss/typography";' in index_css


def test_frontend_ingest_progress_pulses_while_running() -> None:
    """The running ingest progress bar should visibly pulse.

    Checks behaviour, not palette: the class string chosen for the
    ``"running"`` state must carry ``animate-pulse``. The fill colour is left
    free because it is a design token that changes with visual refreshes
    (#236 moved ``bg-emerald-500`` to ``bg-accent``, which broke the old
    literal check: #242).
    """
    ingest_panel = FRONTEND_INGEST_PANEL.read_text()

    # Matches `status.state === "running" ? "<classes>"` across line breaks
    # and captures the class string that ternary branch selects.
    running_branch = re.search(
        r'status\.state === "running"\s*\?\s*"([^"]*)"', ingest_panel
    )
    assert running_branch is not None, "running state no longer picks a class"
    assert "animate-pulse" in running_branch.group(1).split()


def test_pytest_conftest_allows_test_database_url_override() -> None:
    """CI should be able to point DB-gated tests at a custom Postgres DSN."""
    conftest = (REPO_ROOT / "backend" / "tests" / "conftest.py").read_text()

    assert "os.environ.get(" in conftest
    assert '"TEST_DATABASE_URL"' in conftest
    assert 'os.environ["TEST_DATABASE_URL"] = TEST_DATABASE_URL' in conftest
    assert 'os.environ["DATABASE_URL"] = TEST_DATABASE_URL' in conftest


def test_ollama_seeded_fixtures_skip_before_ingesting_when_offline() -> None:
    """Fixtures that ingest seed docs must request Ollama before doing work."""
    api_tests = (REPO_ROOT / "backend" / "tests" / "test_api.py").read_text()
    retrieval_tests = (
        REPO_ROOT / "backend" / "tests" / "test_retrieval.py"
    ).read_text()
    api_start = api_tests.index("async def seeded_db(")
    retrieval_start = retrieval_tests.index("async def seeded_retrieval(")
    api_fixture_header = api_tests[api_start : api_tests.index("):", api_start)]
    retrieval_fixture_header = retrieval_tests[
        retrieval_start : retrieval_tests.index("):", retrieval_start)
    ]

    assert "async def seeded_db(" in api_fixture_header
    assert "require_db" in api_fixture_header
    assert "require_ollama" in api_fixture_header
    assert "async def seeded_retrieval(" in retrieval_fixture_header
    assert "require_db" in retrieval_fixture_header
    assert "require_ollama" in retrieval_fixture_header


def test_pytest_conftest_builds_maintenance_dsn_from_parsed_path() -> None:
    """Maintenance DB setup must preserve credentials while replacing the DB."""
    from conftest import _maintenance_database_dsn

    test_dsn = "postgresql://user:my%2Fcopilot_test%2Fpass@localhost:5432/copilot_test"

    assert (
        _maintenance_database_dsn(test_dsn)
        == "postgresql://user:my%2Fcopilot_test%2Fpass@localhost:5432/postgres"
    )
    assert (
        _maintenance_database_dsn(
            "postgresql+asyncpg://user:pass@localhost:5432/copilot_test"
        )
        == "postgresql://user:pass@localhost:5432/postgres"
    )


def test_ingestion_docs_describe_chunk_size_as_characters() -> None:
    """Chunk-size docs must match RecursiveCharacterTextSplitter semantics."""
    config = (REPO_ROOT / "backend" / "app" / "core" / "config.py").read_text()
    ingestion = (
        REPO_ROOT / "backend" / "app" / "services" / "ingestion.py"
    ).read_text()

    assert "Characters per chunk" in config
    assert "Character budget per chunk" in ingestion
    assert "Token budget per chunk" not in ingestion


def test_pytest_coverage_gate_requires_at_least_90_percent() -> None:
    """The CI coverage gate should enforce the requested 90% line floor."""
    pyproject = tomllib.loads(BACKEND_PYPROJECT.read_text())
    addopts = pyproject["tool"]["pytest"]["ini_options"]["addopts"]

    assert "--cov-fail-under=90" in addopts
    assert "--cov-fail-under=100" not in addopts


def _collected_eval_tests(*extra_args: str) -> list[str]:
    """Return test IDs pytest would run under ``tests/eval`` with ``extra_args``.

    Runs a real ``--collect-only`` subprocess so the assertion covers the
    effective configuration (``addopts`` + CLI), not just the TOML text.
    ``--no-cov`` keeps the 90% coverage gate from failing a collect-only run.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "tests/eval",
            *extra_args,
        ],
        cwd=REPO_ROOT / "backend",
        check=False,
        capture_output=True,
        text=True,
    )
    return [line for line in result.stdout.splitlines() if "::" in line]


def test_default_pytest_run_excludes_slow_eval_suite() -> None:
    """Plain ``pytest tests/`` must not run the 20–45 min golden-set eval (#10).

    ``scripts/dev-backend.sh`` runs pytest before starting uvicorn, so an
    eval run here would block ``make dev-be`` for half an hour. The fast,
    Ollama-free gate in ``test_golden_set_fast.py`` (#35) is allowed — only
    the slow, ``eval``-marked module must stay out.
    """
    collected = _collected_eval_tests()
    assert collected, "the fast golden-set gate should run by default"
    assert not [t for t in collected if "test_golden_set.py::" in t]


def test_explicit_eval_marker_still_selects_golden_set() -> None:
    """``pytest -m eval`` overrides the default deselection and runs the eval."""
    assert len(_collected_eval_tests("-m", "eval")) > 0
