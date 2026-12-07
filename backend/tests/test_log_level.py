"""``LOG_LEVEL`` is a real, validated setting applied at startup (#255).

It was documented in the example env file and ``CLAUDE.md`` for a long time
while no code read it. Now ``Settings.log_level`` validates it (a typo fails
at startup instead of silently logging at the wrong level) and both entry
points apply it: the API lifespan and the MCP server's ``main``.
"""

import logging
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.log_config import configure_logging


@pytest.fixture
def restore_root_level() -> Iterator[None]:
    """Put the root logger's level back after a test changes it."""
    root = logging.getLogger()
    before = root.level
    yield
    root.setLevel(before)


def test_default_is_info() -> None:
    assert Settings().log_level == "INFO"


def test_case_insensitive_and_normalised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", " debug ")

    assert Settings().log_level == "DEBUG"


def test_unknown_level_fails_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "verbose")

    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.usefixtures("restore_root_level")
def test_configure_logging_sets_the_root_level() -> None:
    configure_logging("WARNING")

    assert logging.getLogger().level == logging.WARNING


@pytest.mark.usefixtures("restore_root_level")
async def test_api_lifespan_applies_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.main as main_module

    applied: list[str] = []

    async def no_db() -> None:
        return None

    monkeypatch.setattr(main_module, "init_db", no_db)
    monkeypatch.setattr(main_module, "configure_logging", applied.append)
    monkeypatch.setattr(settings, "log_level", "ERROR")

    async with main_module.lifespan(main_module.app):
        pass

    assert applied == ["ERROR"]


@pytest.mark.usefixtures("restore_root_level")
def test_mcp_entry_point_applies_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.mcp_server as mcp_server

    applied: list[str] = []
    monkeypatch.setattr(mcp_server, "configure_logging", applied.append)
    monkeypatch.setattr(settings, "log_level", "DEBUG")
    monkeypatch.setattr(settings, "mcp_server_enabled", False)

    assert mcp_server.main() == mcp_server.EXIT_DISABLED
    assert applied == ["DEBUG"]
