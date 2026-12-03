"""Thin read-only Gmail REST connector (#73, ADR-009).

This is the only module that knows Gmail's wire format. It speaks to
three endpoints of the Gmail API v1, all read-only and all covered by the
single ``gmail.readonly`` scope requested by :mod:`app.services.gmail_auth`:

* ``users.messages.list`` — bounded by a search query such as
  ``newer_than:60d`` for the first full sync;
* ``users.messages.get`` with ``format=full`` — headers + MIME parts, so
  the body can be decoded **in memory** (it is never written anywhere);
* ``users.history.list`` with ``historyTypes=messageAdded`` — the cheap
  incremental path, paged until ``nextPageToken`` runs out.

Design notes:

* **Protocol first.** The sync service depends on :class:`GmailConnector`,
  not on this REST class, so an MCP-backed connector (Google's 2027-02-01
  guidance for *external* agents) can replace it without touching sync,
  extraction or reminders. Likewise, auth comes in through the #72
  :class:`GmailCredentialsProvider` seam only.
* **Typed errors for the two responses the sync loop must react to.**
  ``history.list`` answering 404 means the stored ``historyId`` is out of
  Google's retention window (typically ≥ 1 week) → :class:`GmailHistoryExpired`
  → bounded full sync. 403 ``rateLimitExceeded`` / ``userRateLimitExceeded``
  / ``RESOURCE_EXHAUSTED`` and any 429 → :class:`GmailRateLimited` →
  exponential backoff. Every other HTTP error surfaces as the ordinary
  ``httpx.HTTPStatusError`` (a permission-denied 403 must not be retried).
* **401 is reported, not handled (#143).** A 401 means Gmail rejected the
  bearer token, typically because the grant was revoked while the cached
  token still looked unexpired. The connector raises
  :class:`GmailUnauthorized` and offers :meth:`refresh_credentials`; the
  sync service decides *whether* to refresh and retry (once per sync), so
  the retry budget lives next to the other retry policy, not here.
* **Bodies.** The ``text/plain`` part wins; an HTML-only message is
  stripped to visible text by :func:`strip_html`. Attachments are ignored
  (PDF bills are the #84 stretch).
* Uses the project's existing ``httpx`` client, like the Drive connector;
  no Google client library is added (the Drive connector set that pattern).
"""

from __future__ import annotations

import base64
import html as html_module
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from app.services.gmail_auth import GmailCredentialsProvider

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"

# Google's 403 reasons that mean "slow down", as opposed to "forbidden".
RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
RATE_LIMIT_STATUS = "RESOURCE_EXHAUSTED"


class GmailConnectorError(RuntimeError):
    """Base class for the typed Gmail connector failures."""


class GmailHistoryExpired(GmailConnectorError):
    """``history.list`` returned 404: the stored ``historyId`` is too old."""


class GmailRateLimited(GmailConnectorError):
    """Gmail asked us to back off (403 rate-limit reason or 429)."""


class GmailUnauthorized(GmailConnectorError):
    """Gmail answered 401: it no longer accepts the access token we sent.

    Happens when the user revokes the app at Google while the cached token
    still looks unexpired locally (#143). The sync reacts with one forced
    refresh; the message never contains the token.
    """


@dataclass(frozen=True)
class GmailMessage:
    """One fetched message, decoded in memory for the processor seam.

    ``body_text`` is the decoded body (plain text preferred, HTML stripped
    otherwise). It is handed to the processor and then dropped; nothing in
    this layer persists it (ADR-009 privacy table).
    """

    id: str
    thread_id: str
    history_id: str
    sender: str
    subject: str
    received_at: datetime
    label_ids: tuple[str, ...]
    body_text: str


@dataclass(frozen=True)
class HistoryPage:
    """Everything a partial sync needs from one ``history.list`` walk."""

    message_ids: tuple[str, ...]  # messages added since the cursor, deduped
    history_id: str  # the new cursor to store once every id is processed


class GmailConnector(Protocol):
    """What the sync service needs from a mailbox source (REST today, MCP later)."""

    async def list_message_ids(self, query: str) -> list[str]:
        """Return every message id matching a Gmail search query."""
        ...

    async def get_message(self, message_id: str) -> GmailMessage:
        """Fetch one message with headers and decoded body text."""
        ...

    async def list_added_message_ids(self, start_history_id: str) -> HistoryPage:
        """Return ids added since ``start_history_id`` plus the new cursor.

        Raises:
            GmailHistoryExpired: the cursor is outside Gmail's history window.
        """
        ...

    async def refresh_credentials(self) -> None:
        """Replace the credentials after a :class:`GmailUnauthorized` (#143).

        Every read method may raise :class:`GmailUnauthorized`; the caller
        invokes this at most once per sync and then retries the read.

        Raises:
            GmailReauthRequired: the grant is dead; the user must reconnect.
        """
        ...


class GmailRestConnector:
    """Gmail API v1 over the project's async ``httpx`` client."""

    def __init__(self, credentials: GmailCredentialsProvider, http_client: Any) -> None:
        """Create a connector bound to one credentials provider and HTTP client.

        Args:
            credentials: #72 seam; asked for a bearer token on every call so
                refreshes and re-auth state stay in one place.
            http_client: ``httpx.AsyncClient`` (or a test double with ``get``).
        """
        self._credentials = credentials
        self._http = http_client

    async def list_message_ids(self, query: str) -> list[str]:
        """Page ``users.messages.list`` for ``query`` and collect the ids."""
        ids: list[str] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"q": query, "maxResults": 500}
            if page_token:
                params["pageToken"] = page_token
            payload = await self._get_json(f"{GMAIL_API_BASE}/messages", params)
            ids.extend(str(item["id"]) for item in payload.get("messages", []))
            page_token = payload.get("nextPageToken")
            if not page_token:
                return ids

    async def get_message(self, message_id: str) -> GmailMessage:
        """Fetch one message with ``format=full`` and decode it in memory."""
        payload = await self._get_json(
            f"{GMAIL_API_BASE}/messages/{message_id}", {"format": "full"}
        )
        return _parse_message(payload)

    async def list_added_message_ids(self, start_history_id: str) -> HistoryPage:
        """Walk ``users.history.list`` from the cursor, collecting added ids."""
        seen: dict[str, None] = {}  # insertion-ordered set
        history_id = start_history_id
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "startHistoryId": start_history_id,
                "historyTypes": "messageAdded",
            }
            if page_token:
                params["pageToken"] = page_token
            payload = await self._get_json(
                f"{GMAIL_API_BASE}/history", params, history=True
            )
            for record in payload.get("history", []):
                for added in record.get("messagesAdded", []):
                    seen.setdefault(str(added["message"]["id"]), None)
            history_id = str(payload.get("historyId", history_id))
            page_token = payload.get("nextPageToken")
            if not page_token:
                return HistoryPage(message_ids=tuple(seen), history_id=history_id)

    async def refresh_credentials(self) -> None:
        """Force a token refresh through the #72 seam; the token is not kept here.

        ``invalid_grant`` surfaces as :class:`GmailReauthRequired` (and is
        persisted by the provider). The next ``_get_json`` asks the provider
        again and so picks up the refreshed token.
        """
        await self._credentials.get_access_token(self._http, force_refresh=True)

    async def _get_json(
        self, url: str, params: dict[str, Any], *, history: bool = False
    ) -> dict[str, Any]:
        """GET with a fresh bearer token; map Gmail's status codes to typed errors."""
        token = await self._credentials.get_access_token(self._http)
        response = await self._http.get(
            url, headers={"Authorization": f"Bearer {token}"}, params=params
        )
        status = int(response.status_code)
        if status == 401:
            # Fixed text on purpose: nothing from the request (which carries
            # the bearer token) may reach logs or the sync-state row.
            raise GmailUnauthorized("Gmail rejected the access token (HTTP 401)")
        if history and status == 404:
            raise GmailHistoryExpired("stored historyId is outside Gmail's history")
        if status == 429 or (status == 403 and _is_rate_limit(response)):
            raise GmailRateLimited(f"Gmail rate limit (HTTP {status})")
        response.raise_for_status()
        return dict(response.json())


def _is_rate_limit(response: Any) -> bool:
    """True when a 403 body carries one of Google's rate-limit markers."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        return False
    if error.get("status") == RATE_LIMIT_STATUS:
        return True
    reasons = {item.get("reason") for item in error.get("errors", [])}
    return bool(reasons & RATE_LIMIT_REASONS)


# --- message parsing -------------------------------------------------------


def _parse_message(payload: dict[str, Any]) -> GmailMessage:
    """Turn a ``format=full`` message resource into a :class:`GmailMessage`."""
    mime = payload.get("payload", {})
    headers = {
        str(h.get("name", "")).lower(): str(h.get("value", ""))
        for h in mime.get("headers", [])
    }
    # internalDate is epoch milliseconds (as a string) in UTC.
    received_at = datetime.fromtimestamp(
        int(payload.get("internalDate", "0")) / 1000, tz=UTC
    )
    return GmailMessage(
        id=str(payload["id"]),
        thread_id=str(payload.get("threadId", "")),
        history_id=str(payload.get("historyId", "")),
        sender=headers.get("from", ""),
        subject=headers.get("subject", ""),
        received_at=received_at,
        label_ids=tuple(str(label) for label in payload.get("labelIds", [])),
        body_text=_decode_body(mime),
    )


def _decode_body(mime: dict[str, Any]) -> str:
    """Prefer the ``text/plain`` part; else strip the ``text/html`` one."""
    plain = _find_part(mime, "text/plain")
    if plain is not None:
        return _decode_part_data(plain).strip()
    html = _find_part(mime, "text/html")
    if html is not None:
        return strip_html(_decode_part_data(html))
    return ""


def _find_part(part: dict[str, Any], mime_type: str) -> dict[str, Any] | None:
    """Depth-first search of the MIME tree for the first part of ``mime_type``."""
    if str(part.get("mimeType", "")).lower() == mime_type and part.get("body", {}).get(
        "data"
    ):
        return part
    for child in part.get("parts", []):
        found = _find_part(child, mime_type)
        if found is not None:
            return found
    return None


def _decode_part_data(part: dict[str, Any]) -> str:
    """Decode Gmail's URL-safe, unpadded base64 body data to text."""
    data = str(part.get("body", {}).get("data", ""))
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


# --- HTML stripping ---------------------------------------------------------

_DROP_BLOCKS = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_BLOCK_TAGS = re.compile(
    r"</?(p|br|div|tr|li|h[1-6]|table|ul|ol|blockquote)\b[^>]*>", re.I
)
_ANY_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v ]+")


def strip_html(html: str) -> str:
    """Reduce an HTML body to its visible text, one line per block element.

    Mirrors the golden-set fixture stripper (``tests/eval``) so evidence
    substring checks behave the same in tests and in production: script
    and style blocks vanish, block-level tags become newlines, every other
    tag is removed, entities are decoded, and blank lines are dropped.
    """
    text = _DROP_BLOCKS.sub("", html)
    text = _BLOCK_TAGS.sub("\n", text)
    text = _ANY_TAG.sub("", text)
    text = html_module.unescape(text)
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)
