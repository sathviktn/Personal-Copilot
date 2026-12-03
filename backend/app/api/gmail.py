"""Gmail OAuth endpoints (#72) — disabled by default.

Every route 404s until ``GMAIL_ENABLED=true`` and OAuth app credentials
are configured, so a default install exposes no Gmail surface at all.
Mirrors :mod:`app.api.google_drive`. Token exchange writes the token JSON
to a local file only; access/refresh tokens are never returned to the
browser. ``/gmail/status`` additionally reports ``reason="reauth_required"``
when the saved refresh token has been rejected (weekly, in Google's
"Testing" publishing status) so the UI can offer **Reconnect Gmail**.
"""

import logging
import secrets

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from app.core.config import settings
from app.models.schemas import (
    GmailAuthCallbackResponse,
    GmailAuthUrlResponse,
    GmailStatusResponse,
)
from app.services.gmail_auth import GmailAuthError, GmailAuthService

logger = logging.getLogger(__name__)

router = APIRouter()

STATE_COOKIE = "gmail_auth_state"


def _require_gmail_enabled() -> None:
    """Reject Gmail routes until the user has opted in and configured OAuth."""
    if not settings.gmail_enabled:
        raise HTTPException(status_code=404, detail="Gmail integration is disabled")


async def _exchange_code(
    gmail_auth: GmailAuthService, request: Request, code: str
) -> None:
    """Exchange a callback code with the shared or a short-lived HTTP client."""
    http_client = getattr(request.app.state, "http_client", None)
    if http_client is not None:
        await gmail_auth.exchange_code_for_token(code=code, http_client=http_client)
        return
    async with httpx.AsyncClient(timeout=10) as transient_client:
        await gmail_auth.exchange_code_for_token(
            code=code, http_client=transient_client
        )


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
    return GmailAuthCallbackResponse(
        status="authenticated",
        token_saved=gmail_auth.has_token(),
        token_path=str(gmail_auth.token_path),
    )


@router.get("/gmail/status", response_model=GmailStatusResponse)
async def gmail_status() -> GmailStatusResponse:
    """Report whether Gmail is connected, and why not if it isn't."""
    _require_gmail_enabled()
    gmail_auth = GmailAuthService()
    status = gmail_auth.status()
    return GmailStatusResponse(
        connected=status.connected,
        reason=status.reason,
        token_path=str(gmail_auth.token_path),
    )
