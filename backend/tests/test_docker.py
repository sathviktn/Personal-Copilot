"""Static checks for the backend container image definition.

The image is built with ``uv sync --frozen --no-dev``; these tests guard the
runtime command so it never re-syncs (and downloads) the dev dependency
group on container start (#11). The behavioural check — the container
starting with networking disabled — lives in the PR verification because
it needs Docker, which CI's pytest job doesn't have.
"""

import json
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
