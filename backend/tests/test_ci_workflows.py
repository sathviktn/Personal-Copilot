"""Guards on the GitHub Actions workflows themselves (#15, #258).

Old action majors run on deprecated Node runtimes and miss features such as
uv's built-in cache. These tests fail if a workflow pins an action below the
supported major, pins one to anything but a full commit SHA, runs without a
``permissions:`` block, or if backend CI stops caching uv downloads.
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

# Every action is pinned to a full commit SHA, with the release it stands for
# in a trailing comment (#258): a tag can be moved to other code after review,
# a commit cannot. Dependabot (github-actions ecosystem) bumps the SHA and the
# comment together.
SHA_PIN = re.compile(r"[0-9a-f]{40}")

# The trailing comment names an exact release (``v10.4.1``, not ``v10``), so a
# reader sees which version the SHA is without looking it up.
EXACT_VERSION = re.compile(r"v(\d+)\.\d+\.\d+")

# ``uses: owner/repo@ref  # vX.Y.Z`` on one line. Read from the raw text because
# YAML parsing drops the comment; the YAML parse below is the cross-check
# that this line scan misses no step.
USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(?:\s+#\s*(\S+))?")


def _workflow_files() -> list[Path]:
    """Every workflow file, ``.yml`` and ``.yaml``."""
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


def _steps() -> list[tuple[str, dict]]:
    """(workflow file, step) for every step in every workflow, parsed as YAML
    so quoting and comments can't hide or fake a ``uses:`` value."""
    found = []
    for workflow in _workflow_files():
        jobs = (yaml.safe_load(workflow.read_text()) or {}).get("jobs", {})
        for job in jobs.values():
            for step in job.get("steps", []):
                found.append((workflow.name, step))
    return found


def _uses_lines() -> list[tuple[str, str, str, str]]:
    """Every ``uses:`` line as (file, action, ref, trailing comment or "")."""
    found = []
    for workflow in _workflow_files():
        for line in workflow.read_text().splitlines():
            match = USES_LINE.match(line)
            if match:
                action, _, ref = match[1].strip("'\"").partition("@")
                found.append((workflow.name, action, ref, match[2] or ""))
    return found


def _uses() -> list[tuple[str, str, int]]:
    """Every pinned action as (file, action, major), the major read from the
    exact release named in the pin's trailing comment."""
    found = []
    for name, action, _, comment in _uses_lines():
        match = EXACT_VERSION.fullmatch(comment)
        if match:
            found.append((name, action, int(match[1])))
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


def test_line_scan_sees_every_uses_step() -> None:
    """The raw-text scan finds exactly the ``uses:`` values YAML finds, so a
    reformatted step cannot slip past the pin checks below."""
    from_yaml = sorted(
        (name, str(step["uses"])) for name, step in _steps() if "uses" in step
    )
    from_lines = sorted(
        (name, f"{action}@{ref}") for name, action, ref, _ in _uses_lines()
    )
    assert from_lines == from_yaml


def test_actions_are_pinned_to_commit_shas() -> None:
    """``uses: owner/repo@<40-hex SHA>  # vX.Y.Z`` and nothing looser (#258).

    A tag (``@v7``) or a branch can be repointed by whoever controls the
    action's repository; a full commit SHA cannot. The comment keeps the
    pin readable and is what Dependabot rewrites alongside the SHA.
    """
    pins = _uses_lines()
    assert pins, "no workflow uses an action"
    for name, action, ref, comment in pins:
        assert SHA_PIN.fullmatch(ref), f"{name}: {action}@{ref} is not a commit SHA"
        assert EXACT_VERSION.fullmatch(comment), (
            f"{name}: {action}@{ref} needs a trailing `# vX.Y.Z` comment"
        )


def test_every_workflow_declares_its_token_permissions() -> None:
    """A top-level ``permissions:`` block in every workflow (#258).

    Without one a run gets the repository's default ``GITHUB_TOKEN`` scope,
    which can include write access. Workflows that only read the code get
    ``contents: read``; one that needs more names it in the file.
    """
    for workflow in _workflow_files():
        parsed = yaml.safe_load(workflow.read_text()) or {}
        assert isinstance(parsed.get("permissions"), dict), (
            f"{workflow.name} has no top-level permissions block"
        )


# --- Actions minutes (#213) --------------------------------------------------
# The repo is private, so every job is billed, rounded up to a whole minute.
# These guards keep three cost multipliers from creeping back in.

# Branches that receive promotions. The test workflows run where they gate
# one: pull requests into these branches, and pushes to them (#215). A pull
# request into a phase branch is gated by the full local checks instead; the
# repo stays private until the owner makes it public, so every minute spent
# there is metered.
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
def test_test_workflows_only_read_the_repository(name: str) -> None:
    """Tests and image builds need to check the code out, nothing more (#258)."""
    assert _workflow(name)["permissions"] == {"contents": "read"}, name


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
