"""Guards on the security-scanning workflow (#26).

Dependency and secret scanning only help if they run on every change and
fail the build. These tests parse ``.github/workflows/security.yml`` as YAML
and pin the contract:

* it runs on every pull request, whatever its base branch, with no
  ``paths:`` filter (a leaked secret or a vulnerable lockfile can
  arrive in any file), and on a weekly schedule (new CVEs are published
  against lockfiles that haven't changed). Issue branches are scanned through
  their pull request, once, instead of twice (#213);
* ``pip-audit`` audits the locked backend dependencies with hashes;
* ``npm audit`` fails at ``high`` severity;
* gitleaks scans the full history (``fetch-depth: 0``) and the step refuses
  a "no leaks found" result that scanned zero commits.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

SECURITY_WORKFLOW = (
    Path(__file__).resolve().parents[2] / ".github" / "workflows" / "security.yml"
)


@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    """Parsed workflow (PyYAML reads the bare ``on`` key as boolean True)."""
    parsed: dict[Any, Any] = yaml.safe_load(SECURITY_WORKFLOW.read_text())
    return parsed


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    """The ``on:`` block, whichever way YAML parsed the key."""
    triggers: dict[str, Any] = workflow.get("on", workflow.get(True))
    return triggers


def _all_run_scripts(workflow: dict[Any, Any]) -> str:
    """Every ``run:`` script in the workflow, concatenated."""
    return "\n".join(
        str(step.get("run", ""))
        for job in workflow["jobs"].values()
        for step in job["steps"]
    )


def test_runs_on_every_pr_without_path_filters(
    workflow: dict[Any, Any],
) -> None:
    """Scanning is not skipped for changes outside backend/ or frontend/.

    There is no ``push`` trigger: the pull-request run already scanned the
    merged tree (#220, guarded in ``test_ci_workflows.py``).
    """
    triggers = _triggers(workflow)
    assert "pull_request" in triggers
    assert "paths" not in (triggers["pull_request"] or {})


def test_runs_on_a_schedule(workflow: dict[Any, Any]) -> None:
    """New advisories are caught even when nobody pushes."""
    assert _triggers(workflow)["schedule"]


def test_token_is_read_only(workflow: dict[Any, Any]) -> None:
    """Scanners never need write access to the repo."""
    assert workflow["permissions"] == {"contents": "read"}


def test_pip_audit_checks_hashed_lockfile_export(workflow: dict[Any, Any]) -> None:
    """Backend deps come from uv.lock (with hashes), not a fresh resolve."""
    scripts = _all_run_scripts(workflow)
    assert "uv export --frozen" in scripts
    assert "pip-audit" in scripts
    assert "--require-hashes" in scripts


def test_npm_audit_fails_on_high(workflow: dict[Any, Any]) -> None:
    """Frontend audit gates at high severity, per the issue's contract."""
    assert "npm audit --audit-level=high" in _all_run_scripts(workflow)


def test_gitleaks_scans_full_history_and_rejects_empty_scans(
    workflow: dict[Any, Any],
) -> None:
    """Full clone for gitleaks, and a zero-commit scan is treated as failure."""
    job = workflow["jobs"]["scan"]
    checkout = next(s for s in job["steps"] if "actions/checkout" in s.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0
    script = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "gitleaks" in script
    assert "commits scanned" in script
