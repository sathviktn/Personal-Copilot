"""Guards on the GitHub Actions workflows themselves (#15).

Old action majors run on deprecated Node runtimes and miss features such as
uv's built-in cache. These tests fail if a workflow pins an action below the
supported major, or if backend CI stops caching uv downloads.
"""

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
BACKEND_CI = WORKFLOWS / "ci-backend.yml"

# Minimum majors, checked against each action's latest release (Dec 2026).
MINIMUM_MAJOR = {
    "actions/checkout": 7,
    "actions/setup-node": 7,
    "astral-sh/setup-uv": 10,
}


def _uses() -> list[tuple[str, str, int]]:
    """Every ``uses: owner/repo@vN`` across workflows as (file, action, major)."""
    found = []
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        for action, major in re.findall(
            r"uses:\s*([\w.-]+/[\w.-]+)@v(\d+)", workflow.read_text()
        ):
            found.append((workflow.name, action, int(major)))
    return found


@pytest.mark.parametrize("action", sorted(MINIMUM_MAJOR))
def test_actions_are_on_supported_majors(action: str) -> None:
    """Each tracked action is used, and never below its minimum major."""
    pinned = [(f, major) for f, name, major in _uses() if name == action]
    assert pinned, f"{action} not used by any workflow"
    for workflow, major in pinned:
        assert major >= MINIMUM_MAJOR[action], f"{workflow}: {action}@v{major}"


def test_backend_ci_caches_uv_downloads() -> None:
    """setup-uv caching keyed on the lockfile so unchanged deps aren't refetched."""
    ci = BACKEND_CI.read_text()
    assert "enable-cache: true" in ci
    assert "cache-dependency-glob: backend/uv.lock" in ci
