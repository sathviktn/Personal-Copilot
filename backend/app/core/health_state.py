"""Process-local record of degraded states for ``/health`` (#32).

Two things used to fail silently:

* **Hybrid search's full-text leg.** ``RetrievalService._keyword_rows``
  swallows errors and falls back to vector-only so a query never breaks.
  It now reports each outcome here via :func:`record_hybrid_search`; the
  *last* outcome decides ``ok`` vs ``degraded`` (one later success clears
  it, because the leg demonstrably works again).
* **Background jobs.** Ingest, source sync, watcher and wiki compile all
  already ``logger.exception(...)`` when they fail, then bury the error in
  a per-job status string. Rather than threading a new call through every
  one of those modules, :class:`BackgroundErrorHandler` is a logging
  handler on the ``app`` logger that remembers the most recent ERROR. So
  any future background job that logs its failure is covered for free.

Request-path loggers are excluded: a failed ``/query`` already returns an
error to the caller, and the full-text fallback is reported separately.

State is per process and in memory: it resets on restart, which is the
right lifetime for "what has gone wrong since this server started".
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

# Errors newer than this mark /health as degraded (amber dot). Older ones
# are still reported, so the user can see what happened, but stop alarming.
RECENT_ERROR_SECONDS = 15 * 60

# Keep the 30 s health poll small even if an exception message is huge.
MAX_MESSAGE_CHARS = 300

# Loggers on the synchronous request path; see module docstring.
REQUEST_PATH_LOGGERS = frozenset(
    {
        "app.api.query",
        "app.api.health",
        "app.services.retrieval",
        "app.services.rag_service",
    }
)


@dataclass
class BackgroundError:
    """The most recent background failure: who, what, when (UTC)."""

    source: str
    message: str
    at: datetime


@dataclass
class _HealthState:
    """Mutable singleton behind the module functions."""

    hybrid_error: str | None = None
    last_error: BackgroundError | None = None


_state = _HealthState()


def _truncate(text: str) -> str:
    """Clamp ``text`` to :data:`MAX_MESSAGE_CHARS`, marking the cut."""
    if len(text) <= MAX_MESSAGE_CHARS:
        return text
    return text[: MAX_MESSAGE_CHARS - 1] + "…"


def describe_exception(exc: BaseException) -> str:
    """Return ``"ExcType: message"`` — compact, without a traceback."""
    return _truncate(f"{type(exc).__name__}: {exc}")


class BackgroundErrorHandler(logging.Handler):
    """Remember the latest ERROR logged under ``app.*`` (minus request path)."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)

    def emit(self, record: logging.LogRecord) -> None:
        """Store ``record`` as the last background error if it qualifies."""
        if record.name in REQUEST_PATH_LOGGERS:
            return
        message = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            message = f"{message}: {describe_exception(record.exc_info[1])}"
        _state.last_error = BackgroundError(
            source=record.name,
            message=_truncate(message),
            at=datetime.fromtimestamp(record.created, tz=timezone.utc),
        )


def install_error_capture() -> None:
    """Attach the handler to the ``app`` logger once (idempotent)."""
    app_logger = logging.getLogger("app")
    if not any(isinstance(h, BackgroundErrorHandler) for h in app_logger.handlers):
        app_logger.addHandler(BackgroundErrorHandler())


def record_hybrid_search(error: str | None) -> None:
    """Record the latest full-text leg outcome (``None`` = it worked)."""
    _state.hybrid_error = error


def hybrid_search_status() -> tuple[str, str | None]:
    """Return ``("ok" | "degraded", last_error_or_None)`` for the FTS leg."""
    if _state.hybrid_error is None:
        return "ok", None
    return "degraded", _state.hybrid_error


def last_background_error() -> BackgroundError | None:
    """Return the most recent captured background error, if any."""
    return _state.last_error


def background_error_is_recent(now: datetime | None = None) -> bool:
    """Return whether the last background error is inside the alert window."""
    err = _state.last_error
    if err is None:
        return False
    now = now or datetime.now(timezone.utc)
    return (now - err.at).total_seconds() < RECENT_ERROR_SECONDS


def reset() -> None:
    """Forget everything (tests; not used by the app)."""
    _state.hybrid_error = None
    _state.last_error = None
