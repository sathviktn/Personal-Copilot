"""Guards for the hardened Docker Compose stack (#258).

The Compose file is parsed as data and these tests pin what the pre-public
security review asked for, so a later edit cannot quietly undo it:

* the backend's ``DATABASE_URL`` is built from the same ``POSTGRES_*``
  variables (and defaults) the postgres service uses, so overriding the
  password in one place cannot leave the backend logging in with the old one;
* every service drops all Linux capabilities and sets ``no-new-privileges``;
  postgres adds back only the few its entrypoint needs to hand the data
  directory to the ``postgres`` user and step down to it;
* the backend's root filesystem is read-only, with a tmpfs for ``/tmp``
  (upload staging) and the bind-mounted ``/workspace`` as its only writable
  places;
* the frontend runs the unprivileged nginx image, which listens on 8080 inside
  the container; the host still reaches it on 127.0.0.1:3000.

Whether the stack still starts this way is proven by a real ``up`` (quoted in
the #258 PR) and by the Compose workflow on promotion; these tests keep the
file honest between runs.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "infra" / "docker" / "docker-compose.yml"
FRONTEND_DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
NGINX_TEMPLATE = REPO_ROOT / "frontend" / "nginx" / "default.conf.template"

# The postgres entrypoint runs as root to chown the data directory, then
# steps down to the `postgres` user with gosu (setuid/setgid). These are the
# capabilities that needs; everything else stays dropped.
POSTGRES_CAPABILITIES = {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"}

# Port nginx listens on inside the unprivileged image (a non-root process
# cannot bind below 1024).
NGINX_CONTAINER_PORT = 8080


def _services() -> dict[str, dict[str, Any]]:
    """The ``services`` mapping of the default Compose file."""
    services: dict[str, dict[str, Any]] = yaml.safe_load(COMPOSE.read_text())[
        "services"
    ]
    return services


def test_database_url_uses_the_postgres_service_variables() -> None:
    """Each ``${POSTGRES_*:-default}`` of the postgres service appears verbatim
    in the backend's ``DATABASE_URL``, in user, password, database order."""
    postgres_env = _services()["postgres"]["environment"]
    url = _services()["backend"]["environment"]["DATABASE_URL"]
    user, password, database = (
        postgres_env[name]
        for name in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    )
    for expression in (user, password, database):
        assert re.fullmatch(r"\$\{POSTGRES_\w+:-\w+\}", expression), expression
    assert url == f"postgresql://{user}:{password}@postgres:5432/{database}"


@pytest.mark.parametrize("name", ["postgres", "backend", "frontend"])
def test_every_service_drops_capabilities_and_privilege_escalation(
    name: str,
) -> None:
    """``cap_drop: [ALL]`` and ``no-new-privileges`` on every service."""
    service = _services()[name]
    assert service.get("cap_drop") == ["ALL"], name
    assert "no-new-privileges:true" in service.get("security_opt", []), name


@pytest.mark.parametrize("name", ["backend", "frontend"])
def test_app_services_add_no_capability_back(name: str) -> None:
    """The backend and nginx run as non-root users and need none."""
    assert "cap_add" not in _services()[name], name


def test_postgres_adds_back_only_what_its_entrypoint_needs() -> None:
    """chown the data directory, then gosu down to the postgres user."""
    assert set(_services()["postgres"].get("cap_add", [])) == POSTGRES_CAPABILITIES


def test_backend_root_filesystem_is_read_only() -> None:
    """Only /tmp (tmpfs) and the bind-mounted /workspace are writable."""
    backend = _services()["backend"]
    assert backend.get("read_only") is True
    assert backend.get("tmpfs") == ["/tmp"]


def test_frontend_uses_the_unprivileged_nginx_image() -> None:
    """nginx runs as a non-root user; the master process never holds root."""
    from_lines = re.findall(
        r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)",
        FRONTEND_DOCKERFILE.read_text(),
        re.MULTILINE,
    )
    assert from_lines[-1].startswith("nginxinc/nginx-unprivileged:"), from_lines


def test_frontend_port_matches_the_nginx_listen_port() -> None:
    """Host 127.0.0.1:3000 maps to the port nginx actually listens on."""
    assert _services()["frontend"]["ports"] == [
        f"127.0.0.1:3000:{NGINX_CONTAINER_PORT}"
    ]
    listens = re.findall(r"^\s*listen\s+(\d+);", NGINX_TEMPLATE.read_text(), re.M)
    assert listens == [str(NGINX_CONTAINER_PORT)]
    assert re.search(
        rf"^EXPOSE\s+{NGINX_CONTAINER_PORT}$",
        FRONTEND_DOCKERFILE.read_text(),
        re.MULTILINE,
    )


@pytest.mark.parametrize("name", ["postgres", "backend", "frontend"])
def test_every_service_builds_for_arm64(name: str) -> None:
    """CLAUDE.md rule 13: never let an image default to amd64."""
    assert _services()[name].get("platform") == "linux/arm64", name


def test_no_service_image_floats_on_a_bare_major() -> None:
    """``pgvector/pgvector:pg16`` follows every pgvector release; a version
    in the tag (``0.8.7-pg16``) moves only when Dependabot proposes it."""
    image = _services()["postgres"]["image"]
    assert re.fullmatch(r"pgvector/pgvector:\d+\.\d+\.\d+-pg16", image), image
