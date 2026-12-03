"""Formatting is enforced, not just available (#30).

22 backend files had drifted from ``ruff format`` because CI only ran
``ruff check``. These tests fail if the ``--check`` step disappears from CI
again, or if the pre-commit config stops wiring ruff/eslint, so whitespace
churn can't creep back into diffs.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_CI = REPO_ROOT / ".github" / "workflows" / "ci-backend.yml"
PRE_COMMIT = REPO_ROOT / ".pre-commit-config.yaml"


def _backend_ci_run_lines() -> list[str]:
    workflow = yaml.safe_load(BACKEND_CI.read_text())
    return [
        str(step.get("run", ""))
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
    ]


def test_backend_ci_fails_on_unformatted_code() -> None:
    """``ruff format --check`` runs in CI alongside ``ruff check``."""
    runs = _backend_ci_run_lines()
    assert any("ruff format --check" in r for r in runs), runs
    assert any("ruff check" in r for r in runs)


def test_pre_commit_config_wires_ruff_and_eslint() -> None:
    """Local hook config exists and covers both languages."""
    assert PRE_COMMIT.exists(), "no .pre-commit-config.yaml"
    config = yaml.safe_load(PRE_COMMIT.read_text())
    hook_ids = {
        hook["id"] for repo in config["repos"] for hook in repo.get("hooks", [])
    }
    assert {"ruff", "ruff-format"} <= hook_ids, hook_ids
    assert any("eslint" in h for h in hook_ids), hook_ids
