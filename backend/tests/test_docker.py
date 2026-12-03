"""Static checks for the backend container image definition.

The image is built with ``uv sync --frozen --no-dev``; these tests guard the
runtime command so it never re-syncs (and downloads) the dev dependency
group on container start (#11). The behavioural check — the container
starting with networking disabled — lives in the PR verification because
it needs Docker, which CI's pytest job doesn't have.
"""

import json
import re
from pathlib import Path

BACKEND_DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"


def _instructions(keyword: str) -> list[str]:
    """Return the Dockerfile lines that start with ``keyword`` (e.g. ``CMD``)."""
    return [
        line.strip()
        for line in BACKEND_DOCKERFILE.read_text().splitlines()
        if line.strip().upper().startswith(keyword)
    ]


def test_image_installs_only_runtime_dependencies() -> None:
    """The build step syncs the locked runtime group, never the dev group."""
    assert any(
        "uv sync" in run and "--frozen" in run and "--no-dev" in run
        for run in _instructions("RUN")
    )


def test_runtime_command_does_not_resync_dev_dependencies() -> None:
    """``uv run`` re-syncs default groups (incl. dev) unless told not to.

    The container must start the server straight from the pre-built venv
    so startup needs no network and ships no test tooling.
    """
    (cmd,) = _instructions("CMD")
    argv = _exec_form(cmd)
    assert argv[0] == "uvicorn", f"server must start from the venv, got {argv!r}"


def _exec_form(cmd: str) -> list[str]:
    """Parse ``CMD ["a", "b"]`` into ``["a", "b"]``; fail on shell form.

    Shell form (``CMD uv run uvicorn ...``) would hide a ``uv run`` behind
    ``/bin/sh -c``, so it is rejected outright rather than string-matched.
    """
    payload = cmd[len("CMD") :].strip()
    assert payload.startswith("["), f"CMD must use exec form, got {cmd!r}"
    argv = json.loads(payload)
    assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
    return argv


REPO_ROOT = BACKEND_DOCKERFILE.parents[1]
IMAGE_FILES = [
    BACKEND_DOCKERFILE,
    REPO_ROOT / "frontend" / "Dockerfile",
    REPO_ROOT / "infra" / "docker" / "docker-compose.yml",
]


def _image_refs() -> list[tuple[str, str]]:
    """(file, image ref) for every FROM / COPY --from= / compose image: entry."""
    pattern = re.compile(
        r"^\s*(?:FROM\s+(?:--platform=\S+\s+)?|COPY\s+--from=|image:\s*)([^\s/]*[./][^\s]+|[a-z0-9-]+:[^\s]+)",
        re.MULTILINE,
    )
    refs = []
    for path in IMAGE_FILES:
        for ref in pattern.findall(path.read_text()):
            if ":" in ref or "/" in ref:  # skip build-stage aliases like `build`
                refs.append((path.name, ref))
    return refs


def test_no_image_uses_latest_or_an_implicit_tag() -> None:
    """``:latest`` (or no tag) makes builds non-reproducible (#20)."""
    for name, ref in _image_refs():
        tag = ref.rsplit(":", 1)[1] if ":" in ref.rsplit("/", 1)[-1] else ""
        assert tag and tag != "latest", f"{name}: {ref} has no pinned tag"


def test_uv_and_nginx_are_pinned_to_exact_versions() -> None:
    """Tool and server images use exact versions so Dependabot bumps are explicit."""
    refs = dict((ref.split(":")[0], ref.split(":")[1]) for _, ref in _image_refs())
    assert re.fullmatch(r"\d+\.\d+\.\d+", refs["ghcr.io/astral-sh/uv"])
    nginx = re.fullmatch(r"(\d+)\.(\d+)\.\d+-alpine", refs["nginx"])
    assert nginx, refs["nginx"]
    assert (int(nginx[1]), int(nginx[2])) >= (1, 30), "nginx below current stable"


def _dockerignore(directory: str) -> set[str]:
    """Non-comment patterns from ``<directory>/.dockerignore`` (empty if missing)."""
    path = REPO_ROOT / directory / ".dockerignore"
    if not path.exists():
        return set()
    lines = (line.strip() for line in path.read_text().splitlines())
    return {line.rstrip("/") for line in lines if line and not line.startswith("#")}


def test_frontend_build_context_excludes_host_node_modules() -> None:
    """``COPY . .`` must not overwrite the image's ``npm ci`` with host packages.

    Without this, a macOS ``node_modules`` (native bindings for darwin) lands
    in the Linux image and ``vite build`` fails inside rolldown whenever the
    host's packages differ from the lockfile (#20).
    """
    ignored = _dockerignore("frontend")
    assert {"node_modules", "dist"} <= ignored


def test_backend_build_context_excludes_local_venv() -> None:
    """The host ``.venv`` and caches stay out of the backend build context."""
    assert {".venv", "__pycache__", ".pytest_cache"} <= _dockerignore("backend")
