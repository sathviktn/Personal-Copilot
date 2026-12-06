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


# --- Actions minutes (#213) --------------------------------------------------
# The repo is private, so every job is billed, rounded up to a whole minute.
# These guards keep three cost multipliers from creeping back in.

# Branches that receive promotions. The test workflows run where they gate
# one: pull requests into these branches, and pushes to them (#215). A pull
# request into a phase branch is gated by the full local checks instead; the
# repo stays private until 1.0.0, so every minute spent there is metered.
PROMOTION_BRANCHES = ["main", "develop"]

# Workflows that run the test suites or build the images.
TEST_WORKFLOWS = ("ci-backend.yml", "ci-frontend.yml", "compose.yml")

# Every workflow that tests or scans code (close-linked-issues only reacts
# to merges).
CODE_WORKFLOWS = (*TEST_WORKFLOWS, "security.yml")


def _workflow(name: str) -> dict:
    """One workflow file, parsed."""
    parsed: dict = yaml.safe_load((WORKFLOWS / name).read_text())
    return parsed


def _triggers(name: str) -> dict:
    """The ``on:`` block (PyYAML reads the bare ``on`` key as boolean True)."""
    workflow = _workflow(name)
    triggers: dict = workflow.get("on", workflow.get(True))
    return triggers


@pytest.mark.parametrize("name", TEST_WORKFLOWS)
def test_test_workflows_run_only_where_they_gate_a_promotion(name: str) -> None:
    """Suites and image builds run on pull requests into ``develop``/``main``.

    An unfiltered ``push`` trigger ran every workflow twice per commit
    (#213); running them on every phase-branch PR and merge still spent
    about ten billed minutes per issue (#215).
    """
    pull_request = _triggers(name)["pull_request"] or {}
    assert pull_request.get("branches") == PROMOTION_BRANCHES, name


@pytest.mark.parametrize("name", CODE_WORKFLOWS)
def test_no_workflow_runs_again_on_push(name: str) -> None:
    """The merge is not tested a second time (#220).

    A pull-request run tests the merge of head into base, which is exactly
    the tree the merge then puts on the branch. A ``push`` trigger repeated
    that run and doubled the cost of every promotion. ``workflow_dispatch``
    stays so a run can still be started by hand.
    """
    triggers = _triggers(name)
    assert "push" not in triggers, f"{name}: push repeats the pull-request run"
    assert "workflow_dispatch" in triggers, name


def test_security_scans_every_pull_request() -> None:
    """A leaked secret must not wait for a promotion to be found.

    The scan is one short job, so it stays on every pull request whatever
    its base branch.
    """
    assert "branches" not in (_triggers("security.yml")["pull_request"] or {})


@pytest.mark.parametrize("name", CODE_WORKFLOWS)
def test_superseded_pull_request_runs_are_cancelled(name: str) -> None:
    """A second push to a PR cancels the run for the first.

    Only pull-request runs are cancelled; a scheduled or manual run always
    finishes.
    """
    concurrency = _workflow(name)["concurrency"]
    assert "github.workflow" in concurrency["group"], name
    assert "github.ref" in concurrency["group"], name
    assert concurrency["cancel-in-progress"] == (
        "${{ github.event_name == 'pull_request' }}"
    ), name


def test_security_scans_share_one_job() -> None:
    """Three ~15 s scans in three jobs bill three minutes; one job bills one.

    Each scan step still runs when an earlier one fails, so one finding
    cannot hide another.
    """
    jobs = _workflow("security.yml")["jobs"]
    assert len(jobs) == 1, f"security.yml has {len(jobs)} jobs; keep the scans in one"
    (job,) = jobs.values()
    scans = [
        s
        for s in job["steps"]
        if s.get("name") in {"pip-audit", "npm audit", "gitleaks"}
    ]
    assert len(scans) == 3, [s.get("name") for s in job["steps"]]
    for step in scans:
        assert step.get("if") == "${{ !cancelled() }}", step["name"]


# --- Local gate (#246) -------------------------------------------------------
# A pull request into a phase branch gets no test workflow, so the documented
# local gate is the only thing that runs before a promotion. It has to run
# every script Frontend CI runs: #246 reached a promotion pull request because
# CI ran the Playwright suite and the documented gate did not list it.

REPO_ROOT = WORKFLOWS.parents[1]

# Documents that spell the frontend gate out as one command line.
LOCAL_GATE_DOCS = ("CLAUDE.md", "docs/development-guide.md")


def _npm_scripts(text: str) -> list[str]:
    """Names of the scripts in every ``npm run <script>`` found in ``text``."""
    return re.findall(r"npm run ([\w:-]+)", text)


def _frontend_ci_scripts() -> list[str]:
    """The npm scripts Frontend CI runs, in step order."""
    (job,) = _workflow("ci-frontend.yml")["jobs"].values()
    return [
        script for step in job["steps"] for script in _npm_scripts(step.get("run", ""))
    ]


@pytest.mark.parametrize("doc", LOCAL_GATE_DOCS)
def test_local_frontend_gate_runs_every_script_frontend_ci_runs(doc: str) -> None:
    """The documented one-line frontend gate covers all of Frontend CI.

    The gate is the line that starts with the lint step. Scripts are compared
    by exact name, so ``npm run test:e2e`` cannot stand in for ``npm run test``.
    """
    ci_scripts = _frontend_ci_scripts()
    assert "test:e2e" in ci_scripts, "Frontend CI no longer runs the browser suite"

    gates = [
        line
        for line in (REPO_ROOT / doc).read_text().splitlines()
        if line.startswith("cd frontend && npm run lint")
    ]
    assert len(gates) == 1, f"{doc}: expected one frontend gate line, found {gates}"
    missing = [s for s in ci_scripts if s not in _npm_scripts(gates[0])]
    assert not missing, f"{doc}: the local gate does not run {missing}"
