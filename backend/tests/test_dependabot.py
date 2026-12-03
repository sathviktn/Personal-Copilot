"""Dependabot must watch every dependency manifest the repo ships (#21).

The upgrade backlog (Node 20 EOL, 23 npm advisories, unpinned images) built
up silently because nothing proposed updates. These tests fail if a
manifest type is added to the repo without Dependabot coverage, or if
version-update PRs stop targeting the current phase branch.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / ".github" / "dependabot.yml"
CURRENT_PHASE_BRANCH = "phase-2"  # keep in sync with CLAUDE.md "Git Workflow"

# ecosystem -> directories that hold its manifests in this repo
EXPECTED = {
    "uv": {"/backend"},
    "npm": {"/frontend"},
    "github-actions": {"/"},
    "docker": {"/backend", "/frontend"},
    "docker-compose": {"/infra/docker"},
}


def _updates() -> list[dict]:
    config = yaml.safe_load(CONFIG.read_text())
    assert config["version"] == 2
    return config["updates"]


def _dirs(entry: dict) -> set[str]:
    return set(entry.get("directories") or [entry["directory"]])


def test_every_manifest_ecosystem_is_covered() -> None:
    """Each ecosystem used here has an update entry for the right directories."""
    # Sorted list of pairs (not a dict) so duplicate or extra entries fail too.
    covered = sorted((e["package-ecosystem"], d) for e in _updates() for d in _dirs(e))
    assert covered == sorted((eco, d) for eco, dirs in EXPECTED.items() for d in dirs)


def test_version_updates_target_phase_branch_and_are_grouped() -> None:
    """PRs follow the branch flow and batch minor/patch bumps per ecosystem."""
    for entry in _updates():
        name = entry["package-ecosystem"]
        assert entry["target-branch"] == CURRENT_PHASE_BRANCH, name
        assert entry["schedule"]["interval"] == "weekly", name
        groups = entry.get("groups", {})
        assert any(
            set(g.get("update-types", [])) == {"minor", "patch"}
            and g.get("patterns") == ["*"]  # the group must cover every package
            for g in groups.values()
        ), f"{name}: minor/patch updates are not grouped for all packages"


def test_expected_manifests_exist() -> None:
    """Guard the EXPECTED map itself against stale paths."""
    for path in (
        "backend/uv.lock",
        "frontend/package.json",
        "backend/Dockerfile",
        "frontend/Dockerfile",
        "infra/docker/docker-compose.yml",
    ):
        assert (REPO_ROOT / path).exists(), path
