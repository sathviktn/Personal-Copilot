"""Guards for the Docker Compose path from a fresh clone (#204).

Nobody had run ``make compose-up`` end to end until #204, and it failed
before building anything. These tests parse the Compose file, the Makefile
and the Compose CI workflow as data and pin the fixes, so the one-command
path cannot rot silently again:

* the root env file is optional: a fresh clone has none, and a required
  ``env_file`` makes ``docker compose config`` and ``up`` exit 1;
* the Compose frontend's origins are always allowed by CORS, even when the
  user's env file (copied from the example, which lists only the Vite dev
  origins) sets ``CORS_ORIGINS``: Compose ``environment:`` wins over
  ``env_file``;
* the ingest allowlist is exactly the folder the workspace is mounted at, so
  the 403 a user gets for a host path names the path that works;
* ``make compose-up`` creates ``workspace/`` first (Docker Engine on Linux
  would otherwise create the bind source owned by root);
* a CI workflow validates the Compose file and builds both images whenever
  anything that goes into them changes.

The behavioural proof (a cited answer through the running stack) is in the
#204 PR; it needs Docker and Ollama, which the pytest job does not have.
"""

import json
import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "infra" / "docker" / "docker-compose.yml"
MAKEFILE = REPO_ROOT / "Makefile"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "compose.yml"

# Where the Compose frontend is served (see the frontend service's ports).
FRONTEND_ORIGINS = {"http://localhost:3000", "http://127.0.0.1:3000"}


def _backend() -> dict[str, Any]:
    """The backend service of the default Compose file."""
    services: dict[str, dict[str, Any]] = yaml.safe_load(COMPOSE.read_text())[
        "services"
    ]
    return services["backend"]


def _workspace_mount_target() -> str:
    """Container path the repo's ``workspace/`` folder is bind-mounted at."""
    for volume in _backend()["volumes"]:
        source, target = str(volume).split(":")[:2]
        if source.rstrip("/").endswith("/workspace"):
            return target
    raise AssertionError("backend does not mount ../../workspace")


def test_env_file_is_optional_so_a_fresh_clone_starts() -> None:
    """Every ``env_file`` entry uses the long form with ``required: false``.

    The short form (a bare path) is required by default, and Compose then
    refuses ``config`` and ``up`` with "env file … not found".
    """
    entries = _backend().get("env_file", [])
    assert entries, "the backend should still read the user's env file if present"
    for entry in entries:
        assert isinstance(entry, dict), f"short-form env_file is required: {entry!r}"
        assert entry.get("required") is False, entry


def test_compose_frontend_origins_are_always_allowed_by_cors() -> None:
    """``CORS_ORIGINS`` is set in ``environment:`` and includes port 3000.

    Without it, an env file copied from the example (Vite origins only)
    replaces the built-in default and the browser's preflight from :3000
    gets a 400, so the Compose UI cannot reach the API.
    """
    origins = set(json.loads(_backend()["environment"]["CORS_ORIGINS"]))
    assert FRONTEND_ORIGINS <= origins


def test_ingest_allowlist_is_the_workspace_mount() -> None:
    """Only the mounted folder is ingestible, and it is what the 403 names.

    The default allowlist is ``DOCS_FOLDER`` plus ``$HOME``; inside the
    container ``$HOME`` holds nothing of the user's, so Compose pins the
    allowlist to the mount target.
    """
    environment = _backend()["environment"]
    target = _workspace_mount_target()
    assert json.loads(environment["ALLOWED_INGEST_ROOTS"]) == [target]
    assert environment["DOCS_FOLDER"] == target


def _make_recipe(target: str) -> list[str]:
    """Recipe lines (tab-indented) of one Makefile target."""
    lines = MAKEFILE.read_text().splitlines()
    start = lines.index(f"{target}:")
    recipe = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line.strip())
    return recipe


def test_make_compose_up_creates_the_workspace_folder_first() -> None:
    """The bind source exists, owned by the user, before Compose starts."""
    recipe = _make_recipe("compose-up")
    assert recipe[0] == "mkdir -p workspace", recipe
    assert any("docker compose" in line and " up " in f"{line} " for line in recipe)


def test_make_compose_check_validates_and_builds_both_images() -> None:
    """``make compose-check`` is the local twin of the CI job."""
    recipe = " ".join(_make_recipe("compose-check"))
    assert "config" in recipe
    assert re.search(r"\bbuild\b", recipe)


def _workflow() -> dict[str, Any]:
    """The Compose CI workflow (PyYAML reads the ``on:`` key as ``True``)."""
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text())
    return data


def test_compose_workflow_runs_when_image_inputs_change() -> None:
    """The PR trigger covers every file that goes into either image.

    There is no ``push`` trigger: the pull-request run already tests the
    merged tree (#220).
    """
    triggers = _workflow()[True]
    expected = {
        "infra/docker/**",
        "backend/Dockerfile",
        "backend/.dockerignore",
        "backend/pyproject.toml",
        "backend/uv.lock",
        "frontend/Dockerfile",
        "frontend/.dockerignore",
        "frontend/nginx/**",
        "frontend/package.json",
        "frontend/package-lock.json",
        ".github/workflows/compose.yml",
    }
    assert expected <= set(triggers["pull_request"]["paths"])


def test_compose_workflow_validates_config_builds_and_smoke_tests() -> None:
    """The job runs ``config``, builds both images and starts the stack."""
    workflow = _workflow()
    steps = [
        str(step.get("run", ""))
        for job in workflow["jobs"].values()
        for step in job["steps"]
    ]
    # Steps call ``$COMPOSE`` (the workflow-level env), so expand it first.
    script = "\n".join(steps).replace("$COMPOSE", workflow["env"]["COMPOSE"])
    assert "docker compose" in script
    assert re.search(r"\bconfig\b", script)
    assert re.search(r"\bbuild\b", script)
    # The smoke test proves migrations ran and nginx serves the bundle.
    assert "localhost:8000/health" in script
    assert "localhost:3000" in script
