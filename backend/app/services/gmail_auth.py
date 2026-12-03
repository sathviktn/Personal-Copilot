"""Gmail OAuth URL generation, local token persistence, and re-auth state.

Mirrors :mod:`app.services.google_drive_auth` (same structure, same
style) so the two Google integrations stay recognisable side by side.
Differences that matter (ADR-009, ``docs/proactive-assistant.md`` §1):

* The only scope ever requested is ``gmail.readonly``: the app can read
  mail and nothing else. A test asserts this.
* A separate token file (``GMAIL_TOKEN_PATH``) and enable flag
  (``GMAIL_ENABLED``); the OAuth client id/secret are shared with Drive.
* **Re-auth is a first-class state.** Phase 3 decision 1 keeps the Google
  OAuth app in "Testing" status, where refresh tokens expire after 7 days.
  A refresh that fails with ``invalid_grant`` therefore is not an error to
  crash on: the token is marked ``reauth_required`` *in the token file*
  (so a restart remembers), ``/gmail/status`` reports it, and every later
  call short-circuits with :class:`GmailReauthRequired` until the user
  reconnects. The sync loop (#73) catches that and pauses.
* **A revoke shows up as 401, not as an expired token (#143).** If the
  user removes the app's access at Google, the cached access token still
  looks unexpired here, so the normal path would keep sending it. Callers
  that got a 401 ask for ``force_refresh=True``: the refresh is attempted
  regardless of ``expires_at`` and a dead grant answers ``invalid_grant``,
  which lands in the same ``reauth_required`` state as the weekly expiry.

:class:`GmailCredentialsProvider` is the seam between auth and the sync
layer: #73 depends on that protocol, not on this class, so an MCP-backed
implementation can replace the REST one later (Google's 2027-02-01 note
for external agents) without touching extraction, reminders or the UI.
"""

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlencode

import httpx

from app.core.config import settings

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
# Google's OAuth revocation endpoint: POST token=<refresh or access token>.
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_AUTH_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly",)

# Google's error code when a refresh token is expired, revoked, or (in
# "Testing" publishing status) simply older than 7 days.
INVALID_GRANT = "invalid_grant"


class GmailAuthError(RuntimeError):
    """Raised when Gmail OAuth cannot proceed safely (config, no token)."""


class GmailReauthRequired(GmailAuthError):
    """The saved token is unusable; the user must reconnect Gmail.

    Callers (the #73 sync loop) catch this to pause without crashing and
    let ``/gmail/status`` show *Reconnect Gmail*.
    """


@dataclass(frozen=True)
class GmailAuthStatus:
    """What ``/gmail/status`` reports; ``reason`` explains a ``False``."""

    connected: bool
    reason: str | None  # None | "not_connected" | "reauth_required"


@dataclass(frozen=True)
class RevokeResult:
    """Outcome of :meth:`GmailAuthService.revoke` (#82); never carries a token.

    ``revoked`` is ``True`` only when Google answered 200. ``error`` is a
    short, token-free description when a revoke was attempted and failed,
    and ``None`` both on success and when there was nothing to revoke.
    """

    revoked: bool
    error: str | None


@runtime_checkable
class GmailCredentialsProvider(Protocol):
    """The one thing the Gmail sync layer needs from auth.

    Implemented by :class:`GmailAuthService` (REST/OAuth today). A future
    MCP-backed provider implements the same method; #73 must depend only
    on this protocol. Deliberately one method: #143 added a keyword to it
    rather than a second entry point.
    """

    async def get_access_token(
        self, http_client: httpx.AsyncClient, *, force_refresh: bool = False
    ) -> str:
        """Return a usable bearer token, refreshing if needed.

        Args:
            http_client: Client used for the token-endpoint call, if any.
            force_refresh: Skip the cached token and refresh now. Pass
                ``True`` only after the API rejected the current token
                (HTTP 401); callers must bound how often they do (#143).

        Raises:
            GmailReauthRequired: the token is dead; the user must reconnect.
            GmailAuthError: not connected or OAuth config missing.
        """
        ...


class GmailAuthService:
    """Build OAuth URLs, exchange callback codes, and manage the saved token."""

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        token_path: str | Path | None = None,
    ) -> None:
        """Create an auth service using explicit or environment-backed config.

        Args:
            client_id: Google OAuth client ID (shared with Drive by default).
            client_secret: Google OAuth client secret (shared with Drive).
            redirect_uri: Redirect URI registered for ``/gmail/auth/callback``.
            token_path: Local JSON file for the Gmail token payload.
        """
        self.client_id = (
            client_id if client_id is not None else settings.google_drive_client_id
        )
        self.client_secret = (
            client_secret
            if client_secret is not None
            else settings.google_drive_client_secret
        )
        self.redirect_uri = (
            redirect_uri if redirect_uri is not None else settings.gmail_redirect_uri
        )
        self.token_path = Path(
            token_path if token_path is not None else settings.gmail_token_path
        )

    # --- OAuth handshake -------------------------------------------------

    def build_authorization_url(self, state: str | None = None) -> str:
        """Return the browser URL that starts the Gmail OAuth consent flow."""
        self._require_oauth_config()
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(GMAIL_AUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
        }
        if state:
            params["state"] = state
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    async def exchange_code_for_token(
        self, code: str, http_client: httpx.AsyncClient
    ) -> dict[str, Any]:
        """Exchange an OAuth callback code and persist Google's token JSON.

        A successful exchange is a reconnect, so any ``reauth_required``
        flag from a previous dead token is dropped with the old payload.
        """
        self._require_oauth_config()
        response = await http_client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "redirect_uri": self.redirect_uri,
                "grant_type": "authorization_code",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response.raise_for_status()
        token_payload = response.json()
        self.save_token(token_payload)
        return token_payload

    # --- token file --------------------------------------------------------

    def save_token(self, token_payload: dict[str, Any]) -> None:
        """Persist a token payload as local JSON, owner-read/write only."""
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        normalized_payload = self._normalize_token_payload(token_payload)
        fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(fd, "w", encoding="utf-8") as token_file:
            json.dump(normalized_payload, token_file, indent=2, sort_keys=True)

    def load_token(self) -> dict[str, Any] | None:
        """Load the local token JSON if it exists."""
        if not self.token_path.exists():
            return None
        return json.loads(self.token_path.read_text(encoding="utf-8"))

    def has_token(self) -> bool:
        """Return whether a local token file exists (usable or not)."""
        return self.load_token() is not None

    def delete_token(self) -> bool:
        """Delete the local token file; return whether one existed (#82)."""
        try:
            self.token_path.unlink()
        except FileNotFoundError:
            return False
        return True

    async def revoke(self, http_client: Any) -> RevokeResult:
        """Best-effort revoke of the saved grant with Google (#82).

        Prefers the refresh token: revoking it invalidates the whole grant,
        access tokens included. Never raises for network or HTTP failures —
        "Disconnect & delete" must still delete local data when offline —
        and never puts a token in the returned error. Does not touch the
        token file; the caller deletes it afterwards.

        Args:
            http_client: ``httpx.AsyncClient``-like object with ``post``.
        """
        token_payload = self.load_token() or {}
        token = token_payload.get("refresh_token") or token_payload.get("access_token")
        if not token:
            return RevokeResult(revoked=False, error=None)  # nothing to revoke
        try:
            response = await http_client.post(
                GOOGLE_REVOKE_URL,
                data={"token": str(token)},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as exc:
            return RevokeResult(
                revoked=False,
                error=f"{type(exc).__name__}: could not reach Google to revoke",
            )
        if response.status_code != 200:
            return RevokeResult(
                revoked=False,
                error=f"Google revoke endpoint returned HTTP {response.status_code}",
            )
        return RevokeResult(revoked=True, error=None)

    def mark_reauth_required(self) -> None:
        """Flag the saved token as dead so later calls short-circuit.

        Persisted in the token file rather than memory: a restart must not
        retry a refresh token Google has already rejected.
        """
        token_payload = self.load_token() or {}
        token_payload["reauth_required"] = True
        self.save_token(token_payload)

    def status(self) -> GmailAuthStatus:
        """Summarise connection state for ``/gmail/status``."""
        token_payload = self.load_token()
        if token_payload is None:
            return GmailAuthStatus(connected=False, reason="not_connected")
        if token_payload.get("reauth_required"):
            return GmailAuthStatus(connected=False, reason="reauth_required")
        return GmailAuthStatus(connected=True, reason=None)

    # --- access tokens -----------------------------------------------------

    async def get_access_token(
        self, http_client: httpx.AsyncClient, *, force_refresh: bool = False
    ) -> str:
        """Return a usable access token, refreshing the saved one if needed.

        Args:
            http_client: Client for the token-endpoint call, if one is made.
            force_refresh: Refresh even though the cached token is unexpired;
                used after Gmail answered 401 (grant revoked at Google, #143).

        Raises:
            GmailReauthRequired: token flagged dead, refresh got
                ``invalid_grant``, or a forced refresh has no refresh token
                to use (the flag is set before raising in the last two).
            GmailAuthError: not connected, or no refresh token to use.
        """
        token_payload = self.load_token()
        if token_payload is None:
            raise GmailAuthError("Gmail is not connected")
        if token_payload.get("reauth_required"):
            raise GmailReauthRequired("Gmail token expired; reconnect Gmail")

        access_token = token_payload.get("access_token")
        cached_ok = access_token and not self._token_expired(token_payload)
        if cached_ok and not force_refresh:
            return str(access_token)

        refresh_token = token_payload.get("refresh_token")
        if not refresh_token and force_refresh:
            # Google rejected the access token and nothing can replace it:
            # only a reconnect helps, exactly like a rejected refresh token.
            self.mark_reauth_required()
            raise GmailReauthRequired("Gmail access was rejected; reconnect Gmail")
        if not refresh_token:
            raise GmailAuthError("Gmail token expired and cannot refresh")
        refreshed = await self._refresh_access_token(
            http_client=http_client, refresh_token=str(refresh_token)
        )
        return str(refreshed["access_token"])

    async def _refresh_access_token(
        self, *, http_client: httpx.AsyncClient, refresh_token: str
    ) -> dict[str, Any]:
        """Exchange a refresh token; ``invalid_grant`` flips to re-auth state."""
        self._require_oauth_config()
        response = await http_client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if self._is_invalid_grant(response):
            self.mark_reauth_required()
            raise GmailReauthRequired("Gmail refresh token rejected; reconnect Gmail")
        response.raise_for_status()
        refreshed_payload = response.json()
        existing_payload = self.load_token() or {}
        existing_payload.pop("expires_at", None)
        merged_payload = {
            **existing_payload,
            **refreshed_payload,
            "refresh_token": existing_payload.get("refresh_token", refresh_token),
        }
        self.save_token(merged_payload)
        return merged_payload

    @staticmethod
    def _is_invalid_grant(response: Any) -> bool:
        """True for Google's ``invalid_grant`` (400 + that error code)."""
        if getattr(response, "status_code", 200) != 400:
            return False
        try:
            return response.json().get("error") == INVALID_GRANT
        except ValueError:
            return False

    @staticmethod
    def _normalize_token_payload(token_payload: dict[str, Any]) -> dict[str, Any]:
        """Add durable ``expires_at`` so later requests can refresh safely."""
        normalized_payload = dict(token_payload)
        expires_in = normalized_payload.get("expires_in")
        if expires_in is not None and "expires_at" not in normalized_payload:
            normalized_payload["expires_at"] = (
                datetime.now(UTC) + timedelta(seconds=int(expires_in))
            ).isoformat()
        return normalized_payload

    @staticmethod
    def _token_expired(token_payload: dict[str, Any]) -> bool:
        """Whether the persisted token is past (or within 60 s of) expiry."""
        expires_at = token_payload.get("expires_at")
        if not expires_at:
            return False
        return datetime.fromisoformat(str(expires_at)) <= (
            datetime.now(UTC) + timedelta(seconds=60)
        )

    def _require_oauth_config(self) -> None:
        """Raise a readable error naming the missing env vars."""
        missing = []
        if not self.client_id:
            missing.append("GOOGLE_CLIENT_ID")
        if not self.client_secret:
            missing.append("GOOGLE_CLIENT_SECRET")
        if not self.redirect_uri:
            missing.append("GMAIL_REDIRECT_URI")
        if missing:
            raise GmailAuthError(f"Missing Gmail OAuth config: {', '.join(missing)}")
