"""Tests for the repository-level local development automation.

The dev scripts are intentionally covered by backend pytest because they are
the repo's canonical pre-flight gates. Backend and frontend run separately so
their logs never interleave in a single terminal.
"""

import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DEV_SCRIPT = REPO_ROOT / "scripts" / "dev-backend.sh"
FRONTEND_DEV_SCRIPT = REPO_ROOT / "scripts" / "dev-frontend.sh"
MAKEFILE = REPO_ROOT / "Makefile"
BACKEND_MAKEFILE = REPO_ROOT / "backend" / "Makefile"
FRONTEND_MAKEFILE = REPO_ROOT / "frontend" / "Makefile"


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
