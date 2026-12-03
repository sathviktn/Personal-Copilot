"""``pyproject.toml`` is the single source of truth for the app version (#37).

Before this, three numbers disagreed (pyproject 0.1.0, package.json 0.0.0,
``APP_VERSION`` 0.5.0) and none drove the git tag. Now ``config.py`` reads
the version from ``pyproject.toml`` at import time, the frontend's
``package.json`` must carry the same number, and the README badge must
match. A release is "bump pyproject + package.json, update CHANGELOG, tag".
"""

import json
import re
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = REPO_ROOT / "backend" / "pyproject.toml"
PACKAGE_JSON = REPO_ROOT / "frontend" / "package.json"
README = REPO_ROOT / "README.md"
CHANGELOG = REPO_ROOT / "CHANGELOG.md"

SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _pyproject_version() -> str:
    return tomllib.loads(PYPROJECT.read_text())["project"]["version"]


def test_pyproject_version_is_semver() -> None:
    assert SEMVER.match(_pyproject_version())


def test_app_version_comes_from_pyproject() -> None:
    """``APP_VERSION`` is derived, never hand-typed in Python."""
    from app.core.config import APP_VERSION

    assert APP_VERSION == _pyproject_version()
    source = (REPO_ROOT / "backend" / "app" / "core" / "config.py").read_text()
    assert not re.search(r'APP_VERSION\s*=\s*"\d', source), (
        "APP_VERSION must be read from pyproject.toml, not a string literal"
    )


def test_frontend_package_json_matches() -> None:
    assert json.loads(PACKAGE_JSON.read_text())["version"] == _pyproject_version()


def test_readme_badge_matches() -> None:
    match = re.search(r"badge/version-([0-9.]+)-", README.read_text())
    assert match, "README has no version badge"
    assert match[1] == _pyproject_version()


def test_changelog_has_a_section_for_the_current_version() -> None:
    """Every released version must have a dated CHANGELOG heading."""
    headings = re.findall(
        r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}", CHANGELOG.read_text(), re.M
    )
    assert _pyproject_version() in headings


def test_health_reports_the_same_version() -> None:
    from app.main import app

    body = TestClient(app).get("/health").json()
    assert body["version"] == _pyproject_version()
