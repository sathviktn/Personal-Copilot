"""Guards that every place pinning the frontend's Node.js major agrees (#14).

``frontend/.nvmrc`` is the single source of truth: CI reads it via
``node-version-file`` and the Docker build image must use the same major.
Node 20 reached end-of-life in April 2026 while CI and the Dockerfile still
pinned it independently; this test makes that drift impossible.
"""

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
NVMRC = REPO_ROOT / "frontend" / ".nvmrc"
FRONTEND_DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
FRONTEND_CI = REPO_ROOT / ".github" / "workflows" / "ci-frontend.yml"

# Even-numbered majors become LTS; 20 is past end-of-life.
MINIMUM_SUPPORTED_MAJOR = 22


def _nvmrc_major() -> int:
    """Major version from ``.nvmrc`` (accepts ``26``, ``v26`` or ``26.14.0``)."""
    match = re.fullmatch(r"v?(\d+)(?:\.\d+){0,2}", NVMRC.read_text().strip())
    assert match, f"unparseable .nvmrc: {NVMRC.read_text()!r}"
    return int(match[1])


def test_nvmrc_pins_a_supported_lts_major() -> None:
    """The pinned major is an even (LTS) release that is still supported."""
    major = _nvmrc_major()
    assert major % 2 == 0, f"Node {major} is not an LTS line"
    assert major >= MINIMUM_SUPPORTED_MAJOR, f"Node {major} is end-of-life"


def _setup_node_inputs() -> list[dict]:
    """``with:`` blocks of every ``actions/setup-node`` step (parsed YAML,
    so commented-out lines can't satisfy or break the check)."""
    workflow = yaml.safe_load(FRONTEND_CI.read_text())
    return [
        step.get("with", {})
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/setup-node@")
    ]


def test_ci_reads_node_version_from_nvmrc() -> None:
    """CI must not hard-code a Node version that can drift from ``.nvmrc``."""
    inputs = _setup_node_inputs()
    assert inputs, "no actions/setup-node step in frontend CI"
    for with_block in inputs:
        assert with_block.get("node-version-file") == "frontend/.nvmrc"
        assert "node-version" not in with_block


def test_docker_build_image_matches_nvmrc_major() -> None:
    """The frontend build stage uses the same Node major as ``.nvmrc``."""
    match = re.search(
        r"^\s*FROM\s+(?:--platform=\S+\s+)?node:(\d+)",
        FRONTEND_DOCKERFILE.read_text(),
        re.MULTILINE,  # anchored: a commented-out FROM line can't match
    )
    assert match, "frontend Dockerfile has no node: base image"
    assert int(match[1]) == _nvmrc_major()
