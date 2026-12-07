"""Gmail OAuth (#72) and sync (#73) endpoints — disabled by default.

Every route 404s until ``GMAIL_ENABLED=true`` and OAuth app credentials
are configured, so a default install exposes no Gmail surface at all.
Mirrors :mod:`app.api.google_drive`. Token exchange writes the token JSON
to a local file only; access/refresh tokens are never returned to the
browser. ``/gmail/status`` additionally reports ``reason="reauth_required"``
when the saved refresh token has been rejected (weekly, in Google's
"Testing" publishing status) so the UI can offer **Reconnect Gmail**.

Sync (#73) adds the process-local sync state, in the same shape as the
watcher module: one lazily built :class:`GmailSyncService` shared by the
poll loop (a :class:`SingletonTask` the app lifespan starts only when
Gmail is enabled) and the manual ``POST /gmail/sync`` trigger (a second
``SingletonTask`` so the request returns 202 immediately). The service's
own lock makes the two mutually exclusive; the route reports 409 instead
of queueing. The sync service gets its own ``httpx`` client because the
app-wide one has a 2 s timeout tuned for health probes, not for
``messages.get``.

``DELETE /gmail`` (#82) is "Disconnect & delete Gmail data" (ADR-009):
stop and *await* both sync tasks (so a cancelled sync cannot commit a fact
after the purge), best-effort revoke the grant with Google, delete the
token file, then purge every Gmail-derived row in one transaction. The
poll loop stays stopped afterwards — otherwise its next tick would write a
fresh ``gmail_sync_state`` row — and a successful OAuth callback restarts
it, so reconnecting resumes polling without an app restart.

Not connected (#141): the sync service is built with
``account_linked=GmailAuthService.has_token``, so the poll loop that starts
with the app is a no-op until a token file exists (no state row, no Gmail
call), and ``POST /gmail/sync`` answers 409 instead of recording a failure.
"""

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from app.connectors.gmail import GmailRestConnector
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.jobs import SingletonTask
from app.models.schemas import (
    GmailAuthCallbackResponse,
    GmailAuthUrlResponse,
    GmailDisconnectResponse,
    GmailStatusResponse,
    GmailSyncStatus,
    GmailSyncTriggerResponse,
)
from app.services.gmail_auth import GmailAuthError, GmailAuthService
from app.services.gmail_data import purge_gmail_data
from app.services.gmail_pipeline import GmailPipelineProcessor
from app.services.gmail_sync import GmailSyncService, PostgresSyncStateStore

logger = logging.getLogger(__name__)

router = APIRouter()

STATE_COOKIE = "gmail_auth_state"

# Gmail API calls can take a few seconds; the shared app client (2 s) is
# sized for local health probes, so the sync owns its own client.
GMAIL_HTTP_TIMEOUT_SECONDS = 30

_sync_service: GmailSyncService | None = None
_sync_http_client: httpx.AsyncClient | None = None
_poll_task = SingletonTask()  # the periodic loop (lifespan-owned)
_manual_task = SingletonTask()  # one POST /gmail/sync run at a time


def sync_in_progress() -> bool:
    """Whether a Gmail sync (poll-loop run or manual) is writing right now.

    Reads the existing service without creating one, so an install with
    Gmail off never builds a sync service just to answer. The admin API's
    clear/reset guard asks through this instead of the module globals (#255).
    """
    service = _sync_service
    if service is not None and service.is_syncing:
        return True
    return _manual_task.is_running()


def _get_sync_service() -> GmailSyncService:
    """Build the process-wide sync service on first use (REST connector + Postgres).

    The processor is the #132 pipeline (pre-filter → extractor → planner),
    so a real install stores facts and reminders; ``CountingProcessor``
    remains only as the test default inside ``GmailSyncService``. The same
    auth service that supplies bearer tokens also answers "is an account
    linked?" (#141), so both read one token file.
    """
    global _sync_service, _sync_http_client
    if _sync_service is None:
        _sync_http_client = httpx.AsyncClient(timeout=GMAIL_HTTP_TIMEOUT_SECONDS)
        gmail_auth = GmailAuthService()
        connector = GmailRestConnector(
            credentials=gmail_auth, http_client=_sync_http_client
        )
        _sync_service = GmailSyncService(
            connector=connector,
            state_store=PostgresSyncStateStore(AsyncSessionLocal),
            processor=GmailPipelineProcessor(),
            # has_token, not status().connected: a reauth_required token is
            # still "linked" and must keep recording that state for the UI.
            account_linked=gmail_auth.has_token,
        )
    return _sync_service


def start_sync_loop() -> None:
    """Start the poll loop (called by the app lifespan when Gmail is enabled)."""
    _poll_task.ensure(_get_sync_service().run_forever)


async def stop_sync_loop() -> None:
    """Stop the loop and any manual sync, then release the HTTP client.

    Awaits both tasks' unwinding (not just ``cancel()``), so when this
    returns no sync can still be mid-commit — ``DELETE /gmail`` relies on it.
    """
    global _sync_service, _sync_http_client
    await _poll_task.cancel_and_wait()
    await _manual_task.cancel_and_wait()
    if _sync_http_client is not None:
        await _sync_http_client.aclose()
    _sync_service = None
    _sync_http_client = None


def _require_gmail_enabled() -> None:
    """Reject Gmail routes until the user has opted in and configured OAuth."""
    if not settings.gmail_enabled:
        raise HTTPException(status_code=404, detail="Gmail integration is disabled")


@asynccontextmanager
async def _google_http_client(request: Request) -> AsyncIterator[Any]:
    """Yield the app-wide HTTP client, or a short-lived one if there is none.

    The app-wide client only exists while the lifespan runs (and tests swap
    in fakes there), so route tests and odd startups still get a client.
    """
    http_client = getattr(request.app.state, "http_client", None)
    if http_client is not None:
        yield http_client
        return
    async with httpx.AsyncClient(timeout=10) as transient_client:
        yield transient_client


async def _exchange_code(
    gmail_auth: GmailAuthService, request: Request, code: str
) -> None:
    """Exchange a callback code with the shared or a short-lived HTTP client."""
    async with _google_http_client(request) as http_client:
        await gmail_auth.exchange_code_for_token(code=code, http_client=http_client)


@router.get("/gmail/auth/url", response_model=GmailAuthUrlResponse)
async def gmail_auth_url(response: Response) -> GmailAuthUrlResponse:
    """Return the Gmail OAuth browser URL (read-only scope) and set CSRF state."""
    _require_gmail_enabled()
    try:
        oauth_state = secrets.token_urlsafe(32)
        authorization_url = GmailAuthService().build_authorization_url(
            state=oauth_state
        )
    except GmailAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response.set_cookie(STATE_COOKIE, oauth_state, httponly=True, samesite="lax")
    return GmailAuthUrlResponse(authorization_url=authorization_url)


@router.get("/gmail/auth/callback", response_model=GmailAuthCallbackResponse)
async def gmail_auth_callback(
    request: Request,
    response: Response,
    code: str,
    state: str | None = None,
) -> GmailAuthCallbackResponse:
    """Exchange Google's callback code and save the local token JSON."""
    _require_gmail_enabled()
    expected_state = request.cookies.get(STATE_COOKIE)
    if not state or not expected_state or state != expected_state:
        raise HTTPException(status_code=400, detail="Invalid Gmail OAuth state")
    response.delete_cookie(STATE_COOKIE)
    gmail_auth = GmailAuthService()
    try:
        await _exchange_code(gmail_auth=gmail_auth, request=request, code=code)
    except GmailAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.error("Gmail token exchange failed: %s", exc)
        raise HTTPException(
            status_code=502, detail="Gmail token exchange failed"
        ) from exc
    # A (re)connect resumes polling; idempotent if the loop is already up,
    # and needed after DELETE /gmail stopped it.
    start_sync_loop()
    return GmailAuthCallbackResponse(
        status="authenticated",
        token_saved=gmail_auth.has_token(),
        token_path=str(gmail_auth.token_path),
    )


@router.get("/gmail/status", response_model=GmailStatusResponse)
async def gmail_status() -> GmailStatusResponse:
    """Report connection state (#72) plus last sync time/status/error (#73)."""
    _require_gmail_enabled()
    gmail_auth = GmailAuthService()
    status = gmail_auth.status()
    service = _get_sync_service()
    sync_state = await service.state()
    return GmailStatusResponse(
        connected=status.connected,
        reason=status.reason,
        token_path=str(gmail_auth.token_path),
        sync=GmailSyncStatus(
            status=sync_state.status,
            history_id_present=sync_state.history_id is not None,
            last_full_sync_at=sync_state.last_full_sync_at,
            last_partial_sync_at=sync_state.last_partial_sync_at,
            last_error=sync_state.last_error,
            is_syncing=service.is_syncing or _manual_task.is_running(),
        ),
    )


@router.post("/gmail/sync", response_model=GmailSyncTriggerResponse, status_code=202)
async def gmail_sync() -> GmailSyncTriggerResponse:
    """Run one sync now in the background.

    409 when no account is connected (#141: nothing to sync is not a sync
    failure, so no error is recorded) or when a sync is already running.
    """
    _require_gmail_enabled()
    if not GmailAuthService().has_token():
        raise HTTPException(status_code=409, detail="Gmail is not connected")
    service = _get_sync_service()
    if service.is_syncing or _manual_task.is_running():
        raise HTTPException(status_code=409, detail="Gmail sync already running")
    _manual_task.ensure(_run_manual_sync)
    return GmailSyncTriggerResponse(status="started")


async def _run_manual_sync() -> None:
    """Background body of ``POST /gmail/sync``; failures are in the state row."""
    try:
        await _get_sync_service().run_sync()
    except Exception:  # run_sync records sync errors itself; this guards bugs
        logger.exception("manual Gmail sync crashed")


@router.delete("/gmail", response_model=GmailDisconnectResponse)
async def gmail_disconnect(request: Request) -> GmailDisconnectResponse:
    """Disconnect Gmail and delete every piece of Gmail-derived local data.

    Order matters: stop syncing first (so nothing is re-written), revoke
    while the token file still exists, then delete the file and the rows.
    A failed revoke (offline, 4xx) is reported, never raised — local data
    is deleted regardless (ADR-009 privacy table).
    """
    _require_gmail_enabled()
    await stop_sync_loop()  # also drops the in-memory sync service
    gmail_auth = GmailAuthService()
    async with _google_http_client(request) as http_client:
        revoke = await gmail_auth.revoke(http_client=http_client)
    if revoke.error:
        logger.warning(
            "Gmail revoke failed; deleting local data anyway: %s", revoke.error
        )
    token_deleted = gmail_auth.delete_token()
    purge = await purge_gmail_data()
    logger.info(
        "Gmail disconnected: revoked=%s facts=%d reminders=%d",
        revoke.revoked,
        purge.facts_deleted,
        purge.reminders_deleted,
    )
    return GmailDisconnectResponse(
        revoked=revoke.revoked,
        revoke_error=revoke.error,
        facts_deleted=purge.facts_deleted,
        reminders_deleted=purge.reminders_deleted,
        token_deleted=token_deleted,
    )
