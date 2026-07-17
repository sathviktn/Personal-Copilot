"""Google Drive OAuth endpoints (experimental — disabled by default).

Every route 404s until ``GOOGLE_DRIVE_ENABLED=true`` and real OAuth app
credentials are configured, so the default local-first install exposes
no Drive surface at all. Token exchange writes the token JSON to a local
file only — access/refresh tokens are never returned to the browser.
"""

import logging
import secrets

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from app.core.config import settings
from app.models.schemas import (
    GoogleDriveAuthCallbackResponse,
    GoogleDriveAuthUrlResponse,
    GoogleDriveStatusResponse,
)
from app.services.google_drive_auth import (
    GoogleDriveAuthError,
    GoogleDriveAuthService,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _require_google_drive_enabled() -> None:
    """Reject Drive routes until the user has configured a real OAuth app."""
    if not settings.google_drive_enabled:
        raise HTTPException(
            status_code=404,
            detail="Google Drive integration is disabled",
        )


async def _exchange_google_drive_auth_code(
    google_drive_auth: GoogleDriveAuthService,
    request: Request,
    code: str,
) -> None:
    """Exchange a callback code with a shared or short-lived HTTP client."""
    http_client = getattr(request.app.state, "http_client", None)
    if http_client is not None:
        await google_drive_auth.exchange_code_for_token(
            code=code,
            http_client=http_client,
        )
        return
    async with httpx.AsyncClient(timeout=10) as transient_client:
        await google_drive_auth.exchange_code_for_token(
            code=code,
            http_client=transient_client,
        )


@router.get(
    "/google-drive/auth/url",
    response_model=GoogleDriveAuthUrlResponse,
)
async def google_drive_auth_url(
    response: Response,
) -> GoogleDriveAuthUrlResponse:
    """Return the Google Drive OAuth browser URL.

    The endpoint does not redirect automatically. The frontend can show
    or open the URL while keeping the backend responsible for OAuth
    config validation.
    """
    _require_google_drive_enabled()
    try:
        oauth_state = secrets.token_urlsafe(32)
        authorization_url = GoogleDriveAuthService().build_authorization_url(
            state=oauth_state
        )
    except GoogleDriveAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response.set_cookie(
        "google_drive_auth_state",
        oauth_state,
        httponly=True,
        samesite="lax",
    )
    return GoogleDriveAuthUrlResponse(authorization_url=authorization_url)


@router.get(
    "/google-drive/auth/callback",
    response_model=GoogleDriveAuthCallbackResponse,
)
async def google_drive_auth_callback(
    request: Request,
    response: Response,
    code: str,
    state: str | None = None,
) -> GoogleDriveAuthCallbackResponse:
    """Exchange Google's OAuth callback code and save the local token JSON."""
    _require_google_drive_enabled()
    expected_state = request.cookies.get("google_drive_auth_state")
    if not state or not expected_state or state != expected_state:
        raise HTTPException(
            status_code=400,
            detail="Invalid Google Drive OAuth state",
        )
    response.delete_cookie("google_drive_auth_state")
    google_drive_auth = GoogleDriveAuthService()
    try:
        await _exchange_google_drive_auth_code(
            google_drive_auth=google_drive_auth,
            request=request,
            code=code,
        )
    except GoogleDriveAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.error("Google Drive token exchange failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="Google Drive token exchange failed",
        ) from exc
    return GoogleDriveAuthCallbackResponse(
        status="authenticated",
        token_saved=google_drive_auth.has_token(),
        token_path=str(google_drive_auth.google_drive_token_path),
    )


@router.get(
    "/google-drive/status",
    response_model=GoogleDriveStatusResponse,
)
async def google_drive_status() -> GoogleDriveStatusResponse:
    """Return whether a persisted Drive token currently exists locally."""
    _require_google_drive_enabled()
    google_drive_auth = GoogleDriveAuthService()
    return GoogleDriveStatusResponse(
        connected=google_drive_auth.has_token(),
        token_path=str(google_drive_auth.google_drive_token_path),
    )
