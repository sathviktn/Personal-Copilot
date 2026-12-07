"""Apply ``LOG_LEVEL`` to the app's loggers at startup (#255).

Called once by each entry point: the API lifespan (``app.main``) and the
MCP server's ``main`` (``app.mcp_server``). Every module logs through
``logging.getLogger(__name__)``, so setting the root logger's level is
enough.

When nothing has configured logging yet (the MCP server, or a bare
``python -m``), a stderr handler is added. Stderr matters for MCP: stdout is
its protocol channel. Under uvicorn the root logger has no handler of its
own, so the same handler gives app logs a place to go; uvicorn's own
loggers are untouched.
"""

import logging

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging(level: str) -> None:
    """Set the root logger to ``level`` (a validated ``Settings.log_level``).

    Args:
        level: One of ``DEBUG``, ``INFO``, ``WARNING``, ``ERROR``,
            ``CRITICAL``.
    """
    root = logging.getLogger()
    if not root.handlers:
        # basicConfig's default stream is stderr, never stdout.
        logging.basicConfig(format=LOG_FORMAT)
    root.setLevel(level)
