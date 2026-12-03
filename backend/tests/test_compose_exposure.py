"""Guards that Docker Compose never publishes a service beyond loopback (#23).

Personal Copilot has no authentication (single-user, local-first — see
``docs/security.md``), so anything Compose publishes on ``0.0.0.0`` is
reachable from every device on the same Wi-Fi. These tests parse the Compose
files as YAML and assert:

* every published port in the default stack is bound to ``127.0.0.1``;
* Postgres (default ``copilot/copilot`` credentials) is not published at all
  by the default stack — only the opt-in ``docker-compose.dev.yml`` override
  exposes it, and only on loopback, for host-run backends and tests.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_DIR = REPO_ROOT / "infra" / "docker"
DEFAULT_COMPOSE = COMPOSE_DIR / "docker-compose.yml"
DEV_OVERRIDE = COMPOSE_DIR / "docker-compose.dev.yml"


def _services(path: Path) -> dict[str, dict[str, Any]]:
    """Return the ``services`` mapping of a Compose file."""
    data = yaml.safe_load(path.read_text())
    services: dict[str, dict[str, Any]] = data["services"]
    return services


def _published_ports(service: dict[str, Any]) -> list[str]:
    """Short-syntax ``ports:`` entries of one service as strings."""
    return [str(port) for port in service.get("ports", [])]


def _is_loopback_only(port: str) -> bool:
    """True when a short-syntax mapping is pinned to ``127.0.0.1``.

    ``"8000:8000"`` (no host IP) means *all interfaces*; only an explicit
    ``127.0.0.1:`` prefix keeps the port off the LAN.
    """
    return port.startswith("127.0.0.1:")


@pytest.mark.parametrize("name", ["backend", "frontend"])
def test_default_stack_publishes_app_ports_on_loopback_only(name: str) -> None:
    """The API and UI are published, but never on all interfaces."""
    ports = _published_ports(_services(DEFAULT_COMPOSE)[name])
    assert ports, f"{name} should still be reachable from the host"
    assert all(_is_loopback_only(p) for p in ports), ports


def test_default_stack_does_not_publish_postgres() -> None:
    """Postgres stays on the Compose network unless the dev override is used."""
    assert _published_ports(_services(DEFAULT_COMPOSE)["postgres"]) == []


def test_dev_override_publishes_postgres_on_loopback_only() -> None:
    """Host-run backends/tests reach Postgres on 127.0.0.1:5432 via the override."""
    ports = _published_ports(_services(DEV_OVERRIDE)["postgres"])
    assert ports == ["127.0.0.1:5432:5432"]
