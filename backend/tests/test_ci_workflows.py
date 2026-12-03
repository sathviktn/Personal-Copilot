"""Guards on the GitHub Actions workflows themselves (#15).

Old action majors run on deprecated Node runtimes and miss features such as
uv's built-in cache. These tests fail if a workflow pins an action below the
supported major, or if backend CI stops caching uv downloads.
"""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
BACKEND_CI = WORKFLOWS / "ci-backend.yml"

# Minimum majors, checked against each action's latest release (Dec 2026).
MINIMUM_MAJOR = {
    "actions/checkout": 7,
    "actions/setup-node": 7,
    "astral-sh/setup-uv": 10,
}

# Actions that publish ONLY full version tags (no moving `vN` tag). A bare
# `@v10` for these fails at "Set up job" before any step runs (#67).
FULL_VERSION_ONLY = {"astral-sh/setup-uv"}


def _steps() -> list[tuple[str, dict]]:
    """(workflow file, step) for every step in every workflow, parsed as YAML
    so quoting and comments can't hide or fake a ``uses:`` value."""
    found = []
    for workflow in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
        jobs = (yaml.safe_load(workflow.read_text()) or {}).get("jobs", {})
        for job in jobs.values():
            for step in job.get("steps", []):
                found.append((workflow.name, step))
    return found


def _uses() -> list[tuple[str, str, int]]:
    """Every ``uses: owner/repo@vN`` as (file, action, major)."""
    found = []
    for name, step in _steps():
        match = re.fullmatch(
            r"([\w.-]+/[\w.-]+)@v(\d+)(?:\.\S*)?", str(step.get("uses", ""))
        )
        if match:
            found.append((name, match[1], int(match[2])))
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
    setup_uv = [
        step.get("with", {})
        for name, step in _steps()
        if name == BACKEND_CI.name
        and str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert setup_uv, "backend CI has no setup-uv step"
    for with_block in setup_uv:
        assert with_block.get("enable-cache") is True
        assert with_block.get("cache-dependency-glob") == "backend/uv.lock"


def test_actions_without_major_tags_are_pinned_to_full_versions() -> None:
    """``astral-sh/setup-uv@v10`` doesn't resolve; ``@v10.4.1`` does (#67)."""
    for name, step in _steps():
        uses = str(step.get("uses", ""))
        action = uses.split("@", 1)[0]
        if action in FULL_VERSION_ONLY:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@v\d+\.\d+\.\d+", uses), (
                f"{name}: {uses} must pin an exact version (no `vN` tag exists)"
            )
