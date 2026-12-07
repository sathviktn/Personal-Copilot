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

import yaml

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


def test_image_runs_as_an_unprivileged_user() -> None:
    """Uvicorn never runs as root inside the container (#100, security S3).

    A code-execution bug in a parser dependency (pypdf, python-docx, …) would
    otherwise run as root with ``workspace/`` mounted read-write. The user is
    created with UID/GID 1000, the first user on most Linux hosts, so files it
    writes into the bind mount belong to that host user.
    """
    users = _instructions("USER")
    assert users, "backend/Dockerfile has no USER, so the server runs as root"
    user = users[-1].split()[1].split(":")[0]
    assert user not in {"root", "0"}, users[-1]
    # Whole file, not ``_instructions``: the RUN spans continuation lines.
    assert re.search(r"useradd\b.*--uid 1000\b", BACKEND_DOCKERFILE.read_text()), (
        "create the runtime user with a fixed UID 1000"
    )


def test_user_switch_comes_after_every_build_step() -> None:
    """``USER`` follows the last ``RUN``/``COPY``, so only build steps are root."""
    lines = [
        line.strip().split()[0].upper()
        for line in BACKEND_DOCKERFILE.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    last_user = max(i for i, keyword in enumerate(lines) if keyword == "USER")
    build_steps = [i for i, k in enumerate(lines) if k in {"RUN", "COPY"}]
    assert last_user > max(build_steps)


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


def _dockerfile_refs(path: Path) -> list[str]:
    """Image refs from FROM / COPY --from= lines, skipping build-stage aliases."""
    stages: set[str] = set()
    refs: list[str] = []
    for raw in path.read_text().splitlines():
        tokens = raw.split("#", 1)[0].split()
        if not tokens:
            continue
        keyword = tokens[0].upper()
        if keyword == "FROM":
            args = [t for t in tokens[1:] if not t.startswith("--")]
            if not args:
                continue
            refs.append(args[0])
            if len(args) >= 3 and args[1].upper() == "AS":
                stages.add(args[2].lower())
        elif keyword == "COPY":
            for token in tokens[1:]:
                if token.startswith("--from="):
                    source = token.split("=", 1)[1]
                    if source.lower() not in stages and not source.isdigit():
                        refs.append(source)
    return refs


def _image_refs() -> list[tuple[str, str]]:
    """(file, image ref) for every image the Dockerfiles and compose use."""
    refs = []
    for path in IMAGE_FILES:
        if path.suffix in {".yml", ".yaml"}:
            services = (yaml.safe_load(path.read_text()) or {}).get("services", {})
            found = [str(svc["image"]) for svc in services.values() if "image" in svc]
        else:
            found = _dockerfile_refs(path)
        refs.extend((path.name, ref.strip("\"'")) for ref in found)
    return refs


def _tag(ref: str) -> str:
    """The tag of ``registry/repo:tag`` (``""`` if none; digests count as pinned)."""
    if "@sha256:" in ref:
        return "digest"
    last = ref.rsplit("/", 1)[-1]
    return last.rsplit(":", 1)[1] if ":" in last else ""


def test_no_image_uses_latest_or_an_implicit_tag() -> None:
    """``:latest`` (or no tag) makes builds non-reproducible (#20)."""
    refs = _image_refs()
    assert len(refs) >= 4, refs  # python, uv, node, nginx, pgvector
    for name, ref in refs:
        assert "$" not in ref, f"{name}: {ref} is a variable, not a pinned image"
        tag = _tag(ref)
        assert tag and tag != "latest", f"{name}: {ref} has no pinned tag"


def test_uv_and_nginx_are_pinned_to_exact_versions() -> None:
    """Tool and server images use exact versions so Dependabot bumps are explicit."""
    refs = {ref.rsplit(":", 1)[0]: _tag(ref) for _, ref in _image_refs()}
    assert re.fullmatch(r"\d+\.\d+\.\d+", refs["ghcr.io/astral-sh/uv"])
    # The unprivileged build of the official image (#258): same nginx, run as
    # a non-root user listening on 8080.
    nginx_ref = refs["nginxinc/nginx-unprivileged"]
    nginx = re.fullmatch(r"(\d+)\.(\d+)\.\d+-alpine", nginx_ref)
    assert nginx, nginx_ref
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
