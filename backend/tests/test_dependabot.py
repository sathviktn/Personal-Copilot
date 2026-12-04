"""Dependabot must watch every dependency manifest the repo ships (#21).

The upgrade backlog (Node 20 EOL, 23 npm advisories, unpinned images) built
up silently because nothing proposed updates. These tests fail if a
manifest type is added to the repo without Dependabot coverage, or if
version-update PRs target anything but ``develop``.

Why ``develop`` and not the phase branch (#173): Dependabot only reads this
file on the default branch, and a per-phase target had to be bumped by hand
at every phase start. It was not, so nine PRs piled up against a retired
``phase-2`` while an earlier version of this test stayed green: it compared
the config with a constant defined right here, and both went stale together.
``develop`` is permanent, so there is nothing to bump and nothing to forget.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / ".github" / "dependabot.yml"
# The permanent integration branch; never a ``phase-*`` branch (see module docstring).
TARGET_BRANCH = "develop"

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


def test_version_updates_target_develop_and_are_grouped() -> None:
    """PRs go to the permanent branch and batch minor/patch bumps per ecosystem."""
    for entry in _updates():
        name = entry["package-ecosystem"]
        assert not entry["target-branch"].startswith("phase-"), (
            f"{name}: phase branches retire; target {TARGET_BRANCH!r} instead"
        )
        assert entry["target-branch"] == TARGET_BRANCH, name
        # Monthly (#220): every update PR into develop runs the full suites,
        # and Actions minutes are metered. New advisories are still reported
        # weekly by the scheduled Security scan.
        assert entry["schedule"]["interval"] == "monthly", name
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


def test_python_image_language_version_is_not_bumped() -> None:
    """Dependabot must not move the backend image to a new Python (#198).

    For the ``python`` image a "minor" bump is a new language version
    (3.11 -> 3.15 was proposed as part of a "minor and patch" group). The
    interpreter is pinned in ``backend/.python-version`` and CI never builds
    the image, so such a PR goes green without proving anything. Moving to
    a newer Python is a deliberate change across the pin, CI and Dockerfile.
    """
    docker = next(e for e in _updates() if e["package-ecosystem"] == "docker")
    rules = [r for r in docker.get("ignore", []) if r["dependency-name"] == "python"]
    assert len(rules) == 1, "docker entry needs exactly one ignore rule for python"
    assert set(rules[0]["update-types"]) == {
        "version-update:semver-major",
        "version-update:semver-minor",
    }
