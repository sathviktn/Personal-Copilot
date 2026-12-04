"""Request guards that run before any route: Host, Origin and upload size.

The API has no accounts by design (single user, loopback only), so the
browser is the attacker's way in: any page the user visits can send
requests to ``localhost``. Three guards close the gaps the threat model
lists (``docs/security.md``):

* :class:`HostGuardMiddleware` (S2, #99) answers 400 to a ``Host`` outside
  ``ALLOWED_HOSTS``. DNS rebinding makes ``evil.example`` resolve to
  127.0.0.1, but the browser still sends ``Host: evil.example``.
* :class:`OriginGuardMiddleware` (S1, #98) answers 403 to an unsafe-method
  request whose ``Origin`` is present and not in ``CORS_ORIGINS``. CORS only
  hides the *response* from a foreign page; the request (a multipart upload,
  a body-less POST that starts an LLM job) would still run.
* :class:`UploadLimitMiddleware` (S4, #101) answers 413 to a
  ``POST /ingest/upload`` body over ``MAX_UPLOAD_TOTAL_MB``: from
  ``Content-Length`` before reading anything, or while reading a chunked
  body. The file-count cap needs the parsed form, so it lives in the route.

Load-bearing decisions:

* Pure ASGI classes, not ``BaseHTTPMiddleware``: they never buffer the
  response, so the SSE answer stream (#167) passes through untouched.
* Every guard reads :data:`app.core.config.settings` per request instead of
  copying lists at start-up (as Starlette's ``TrustedHostMiddleware`` does),
  so tests can monkeypatch a setting and the guard follows.
* Origins are compared exactly, the same way ``CORSMiddleware`` compares
  them, so a request is never allowed to write by one and refused a read by
  the other. ``Origin: null`` is always foreign. Order is set in
  ``app.main``.
"""

import logging
from collections.abc import Awaitable, Callable

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings

logger = logging.getLogger(__name__)

# Methods that change state. GET/HEAD/OPTIONS stay CORS's business: a
# foreign page may *send* them, but CORS keeps it from reading the answer,
# and a preflight (OPTIONS) must reach CORSMiddleware to be answered.
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The one route that accepts a large body; every other body is small JSON.
UPLOAD_PATH = "/ingest/upload"

MIB = 1024 * 1024


def host_name(host_header: str) -> str:
    """Return the lower-cased host of a ``Host`` header, without its port.

    ``[::1]:8000`` keeps its brackets (``[::1]``), matching how IPv6 hosts
    are written in ``ALLOWED_HOSTS`` and in URLs.
    """
    host = host_header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end != -1 else host
    return host.split(":", 1)[0]


def is_allowed_host(host_header: str, allowed: list[str]) -> bool:
    """Whether ``host_header`` names one of ``allowed`` (any port; ``*`` = all)."""
    if "*" in allowed:
        return True
    name = host_name(host_header)
    return bool(name) and name in {entry.strip().lower() for entry in allowed}


def is_allowed_origin(origin: str, allowed: list[str]) -> bool:
    """Whether a browser ``Origin`` may write, by exact match like CORS.

    No normalisation: browsers serialise ``Origin`` canonically (lower-case
    scheme and host, no default port, no path), and ``CORSMiddleware``
    compares the raw string too. ``null`` is refused even if listed,
    because every sandboxed frame and opaque redirect sends it.
    """
    if origin == "null":
        return False
    return "*" in allowed or origin in allowed


async def _refuse(
    scope: Scope, receive: Receive, send: Send, status: int, detail: str
) -> None:
    """Send a FastAPI-shaped ``{"detail": ...}`` error and stop."""
    response = JSONResponse({"detail": detail}, status_code=status)
    await response(scope, receive, send)


class HostGuardMiddleware:
    """Answer 400 to any HTTP request whose ``Host`` is not allowed (#99)."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app``; the allowed hosts are read per request."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check ``Host`` on HTTP requests; pass lifespan events through."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        host = Headers(scope=scope).get("host", "")
        if is_allowed_host(host, settings.allowed_hosts):
            await self.app(scope, receive, send)
            return
        logger.warning("refused request for unknown Host %r", host)
        await _refuse(
            scope,
            receive,
            send,
            400,
            "Unknown Host header. This API only answers to the names in ALLOWED_HOSTS.",
        )


class OriginGuardMiddleware:
    """Answer 403 to a cross-origin write from an origin not allowed (#98)."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app``; the allowed origins are read per request."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse unsafe methods with a foreign ``Origin``; no ``Origin`` passes."""
        if scope["type"] != "http" or scope["method"] not in UNSAFE_METHODS:
            await self.app(scope, receive, send)
            return
        origin = Headers(scope=scope).get("origin")
        if origin is None or is_allowed_origin(origin, settings.cors_origins):
            await self.app(scope, receive, send)
            return
        logger.warning(
            "refused %s %s from origin %r", scope["method"], scope["path"], origin
        )
        await _refuse(
            scope,
            receive,
            send,
            403,
            "Cross-origin request refused: this origin is not in CORS_ORIGINS.",
        )


def upload_too_large_detail() -> str:
    """The plain sentence the UI shows when an upload is over the total cap."""
    return (
        f"This upload is larger than {settings.max_upload_total_mb} MB, the "
        "limit for one upload (MAX_UPLOAD_TOTAL_MB). Upload fewer files at a "
        "time, or add the folder as a source instead."
    )


def _counting_receive(receive: Receive, limit: int) -> Callable[[], Awaitable[Message]]:
    """Wrap ``receive`` so a body over ``limit`` bytes raises a 413.

    Raised as FastAPI's ``HTTPException`` on purpose: FastAPI re-raises that
    type from its form parsing (any other error becomes a generic 400), and
    the exception handler then sends the 413 with its ``detail``.
    """
    received = 0

    async def wrapped() -> Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status_code=413, detail=upload_too_large_detail())
        return message

    return wrapped


class UploadLimitMiddleware:
    """Cap the body of ``POST /ingest/upload`` at ``MAX_UPLOAD_TOTAL_MB`` (#101)."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app``; the cap is read per request."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """413 on a too-large ``Content-Length``, else count bytes as they come."""
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != UPLOAD_PATH
        ):
            await self.app(scope, receive, send)
            return
        limit = settings.max_upload_total_mb * MIB
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            # Refused on the header alone: nothing read, nothing staged.
            await _refuse(scope, receive, send, 413, upload_too_large_detail())
            return
        # Chunked bodies carry no length, and a declared one is only an
        # upper bound the server enforces; count what actually arrives.
        await self.app(scope, _counting_receive(receive, limit), send)
