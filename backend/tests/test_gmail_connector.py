"""Tests for the thin Gmail REST connector (#73).

No Google network calls anywhere: every HTTP interaction goes through
:class:`FakeHttpClient`, which records requests and replays canned Gmail
JSON. The connector is the only module that knows Gmail's wire format,
so these tests pin: the three endpoints it calls (``messages.list``,
``messages.get`` with ``format=full``, ``history.list`` paged with
``historyTypes=messageAdded``), bearer-token use through the #72
:class:`GmailCredentialsProvider` seam, body decoding (plain text
preferred, HTML-only stripped), and the error mapping the sync service
relies on (404 history → expired, 403/429 → rate limited).
"""

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.connectors.gmail import (
    GMAIL_API_BASE,
    GmailHistoryExpired,
    GmailMessage,
    GmailRateLimited,
    GmailRestConnector,
    GmailUnauthorized,
    strip_html,
)


def _b64url(text: str) -> str:
    """Encode like Gmail does: URL-safe base64, no padding."""
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


@dataclass
class FakeResponse:
    """httpx-like response double: status_code, json(), raise_for_status()."""

    status_code: int
    payload: dict[str, Any] = field(default_factory=dict)

    def json(self) -> dict[str, Any]:
        return self.payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", GMAIL_API_BASE)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )


class FakeHttpClient:
    """Replay canned responses in order per URL suffix; record every GET."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        # url-suffix -> queue of responses (popped front to back)
        self.routes: dict[str, list[FakeResponse]] = {}

    def add(self, suffix: str, *responses: FakeResponse) -> None:
        self.routes.setdefault(suffix, []).extend(responses)

    async def get(
        self, url: str, headers: dict[str, str], params: dict[str, Any]
    ) -> FakeResponse:
        self.requests.append({"url": url, "headers": headers, "params": params})
        for suffix, queue in self.routes.items():
            if url.endswith(suffix) and queue:
                return queue.pop(0)
        raise AssertionError(f"unexpected GET {url} {params}")


class FakeCredentials:
    """``GmailCredentialsProvider`` double returning a fixed bearer token."""

    def __init__(self, token: str = "tok-1") -> None:
        self.token = token
        self.calls = 0
        self.forced: list[bool] = []  # force_refresh of every call, in order

    async def get_access_token(
        self, http_client: Any, *, force_refresh: bool = False
    ) -> str:
        self.calls += 1
        self.forced.append(force_refresh)
        return self.token


def _message_payload(
    message_id: str = "m1",
    *,
    parts: list[dict[str, Any]] | None = None,
    body: dict[str, Any] | None = None,
    mime_type: str = "multipart/alternative",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "mimeType": mime_type,
        "headers": [
            {"name": "From", "value": "Fictional Energy <bills@example.test>"},
            {"name": "Subject", "value": "Your bill is ready"},
            {"name": "Date", "value": "Tue, 02 Dec 2026 10:00:00 +1100"},
        ],
    }
    if parts is not None:
        payload["parts"] = parts
    if body is not None:
        payload["body"] = body
    return {
        "id": message_id,
        "threadId": f"t-{message_id}",
        "historyId": "500",
        "labelIds": ["INBOX", "CATEGORY_UPDATES"],
        # 2026-12-01T23:00:00Z in ms
        "internalDate": "1796166000000",
        "payload": payload,
    }


def _connector(http: FakeHttpClient, creds: FakeCredentials | None = None):
    return GmailRestConnector(credentials=creds or FakeCredentials(), http_client=http)


# --- messages.list -------------------------------------------------------


async def test_list_message_ids_pages_and_sends_bearer_and_query() -> None:
    http = FakeHttpClient()
    http.add(
        "/messages",
        FakeResponse(
            200, {"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "p2"}
        ),
        FakeResponse(200, {"messages": [{"id": "c"}]}),
    )
    creds = FakeCredentials("tok-xyz")

    ids = await _connector(http, creds).list_message_ids("newer_than:60d")

    assert ids == ["a", "b", "c"]
    assert [r["params"].get("q") for r in http.requests] == ["newer_than:60d"] * 2
    assert http.requests[1]["params"]["pageToken"] == "p2"
    assert all(r["headers"]["Authorization"] == "Bearer tok-xyz" for r in http.requests)
    assert all(r["url"].startswith(GMAIL_API_BASE) for r in http.requests)


async def test_list_message_ids_empty_mailbox() -> None:
    http = FakeHttpClient()
    http.add("/messages", FakeResponse(200, {"resultSizeEstimate": 0}))

    assert await _connector(http).list_message_ids("newer_than:60d") == []


# --- messages.get --------------------------------------------------------


async def test_get_message_uses_format_full_and_prefers_plain_text() -> None:
    http = FakeHttpClient()
    http.add(
        "/messages/m1",
        FakeResponse(
            200,
            _message_payload(
                parts=[
                    {"mimeType": "text/html", "body": {"data": _b64url("<p>H $1</p>")}},
                    {"mimeType": "text/plain", "body": {"data": _b64url("Plain $182")}},
                ]
            ),
        ),
    )

    message = await _connector(http).get_message("m1")

    assert http.requests[0]["params"] == {"format": "full"}
    assert isinstance(message, GmailMessage)
    assert message.id == "m1"
    assert message.thread_id == "t-m1"
    assert message.history_id == "500"
    assert message.sender == "Fictional Energy <bills@example.test>"
    assert message.subject == "Your bill is ready"
    assert message.label_ids == ("INBOX", "CATEGORY_UPDATES")
    assert message.received_at == datetime(2026, 12, 1, 23, 0, tzinfo=UTC)
    assert message.body_text == "Plain $182"


async def test_get_message_strips_html_when_no_plain_part() -> None:
    html = (
        "<html><body><h1>Bill</h1>"
        "<p>Amount: <b>$182.40</b> &amp; due 17 Mar</p></body></html>"
    )
    http = FakeHttpClient()
    http.add(
        "/messages/m2",
        FakeResponse(
            200,
            _message_payload(
                "m2", parts=[{"mimeType": "text/html", "body": {"data": _b64url(html)}}]
            ),
        ),
    )

    message = await _connector(http).get_message("m2")

    assert message.body_text == "Bill\nAmount: $182.40 & due 17 Mar"
    assert "<" not in message.body_text


async def test_get_message_single_part_and_nested_multipart() -> None:
    """Non-multipart bodies and text/plain nested inside multipart/mixed."""
    http = FakeHttpClient()
    http.add(
        "/messages/m3",
        FakeResponse(
            200,
            _message_payload(
                "m3", mime_type="text/plain", body={"data": _b64url("single part")}
            ),
        ),
    )
    http.add(
        "/messages/m4",
        FakeResponse(
            200,
            _message_payload(
                "m4",
                mime_type="multipart/mixed",
                parts=[
                    {
                        "mimeType": "multipart/alternative",
                        "parts": [
                            {
                                "mimeType": "text/plain",
                                "body": {"data": _b64url("nested")},
                            }
                        ],
                    },
                    {"mimeType": "application/pdf", "body": {"attachmentId": "x"}},
                ],
            ),
        ),
    )
    connector = _connector(http)

    assert (await connector.get_message("m3")).body_text == "single part"
    assert (await connector.get_message("m4")).body_text == "nested"


async def test_get_message_missing_headers_and_body_are_empty_strings() -> None:
    http = FakeHttpClient()
    payload = _message_payload("m5", parts=[])
    payload["payload"]["headers"] = []
    payload.pop("labelIds")
    http.add("/messages/m5", FakeResponse(200, payload))

    message = await _connector(http).get_message("m5")

    assert message.sender == ""
    assert message.subject == ""
    assert message.body_text == ""
    assert message.label_ids == ()


# --- history.list --------------------------------------------------------


async def test_list_added_message_ids_pages_history_and_returns_cursor() -> None:
    http = FakeHttpClient()
    http.add(
        "/history",
        FakeResponse(
            200,
            {
                "history": [
                    {
                        "id": "501",
                        "messagesAdded": [{"message": {"id": "n1", "threadId": "t"}}],
                    },
                    {"id": "502", "labelsAdded": []},
                ],
                "nextPageToken": "h2",
                "historyId": "600",
            },
        ),
        FakeResponse(
            200,
            {
                "history": [
                    {
                        "id": "503",
                        "messagesAdded": [
                            {"message": {"id": "n2", "threadId": "t"}},
                            {"message": {"id": "n1", "threadId": "t"}},  # duplicate
                        ],
                    }
                ],
                "historyId": "600",
            },
        ),
    )

    page = await _connector(http).list_added_message_ids("500")

    assert page.message_ids == ("n1", "n2")  # deduped, order kept
    assert page.history_id == "600"
    first, second = http.requests
    assert first["params"]["startHistoryId"] == "500"
    assert first["params"]["historyTypes"] == "messageAdded"
    assert "pageToken" not in first["params"]
    assert second["params"]["pageToken"] == "h2"


async def test_list_added_message_ids_no_changes_keeps_cursor_from_response() -> None:
    http = FakeHttpClient()
    http.add("/history", FakeResponse(200, {"historyId": "777"}))

    page = await _connector(http).list_added_message_ids("500")

    assert page.message_ids == ()
    assert page.history_id == "777"


async def test_stale_history_id_404_raises_history_expired() -> None:
    http = FakeHttpClient()
    http.add("/history", FakeResponse(404, {"error": {"code": 404}}))

    with pytest.raises(GmailHistoryExpired):
        await _connector(http).list_added_message_ids("1")


# --- error mapping -------------------------------------------------------


@pytest.mark.parametrize(
    "status, payload",
    [
        (429, {"error": {"code": 429}}),
        (403, {"error": {"errors": [{"reason": "rateLimitExceeded"}]}}),
        (403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}),
        (403, {"error": {"status": "RESOURCE_EXHAUSTED"}}),
    ],
)
async def test_rate_limit_responses_raise_rate_limited(status, payload) -> None:
    http = FakeHttpClient()
    http.add("/messages/m1", FakeResponse(status, payload))

    with pytest.raises(GmailRateLimited):
        await _connector(http).get_message("m1")


async def test_other_403_is_not_treated_as_rate_limit() -> None:
    """A permission-denied 403 must surface, not trigger endless backoff."""
    http = FakeHttpClient()
    http.add(
        "/messages/m1",
        FakeResponse(
            403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}}
        ),
    )

    with pytest.raises(httpx.HTTPStatusError):
        await _connector(http).get_message("m1")


@pytest.mark.parametrize("suffix", ["/messages", "/messages/m1", "/history"])
async def test_401_raises_unauthorized_without_refreshing_or_retrying(suffix) -> None:
    """#143: the connector only *reports* a 401; the sync owns the one retry."""
    http = FakeHttpClient()
    http.add(suffix, FakeResponse(401, {"error": {"code": 401}}))
    creds = FakeCredentials("tok-revoked")
    connector = _connector(http, creds)

    with pytest.raises(GmailUnauthorized) as raised:
        if suffix == "/messages":
            await connector.list_message_ids("newer_than:60d")
        elif suffix == "/history":
            await connector.list_added_message_ids("500")
        else:
            await connector.get_message("m1")

    assert len(http.requests) == 1  # no retry inside the connector
    assert creds.forced == [False]  # and no forced refresh either
    assert "tok-revoked" not in str(raised.value)


async def test_refresh_credentials_forces_a_refresh_through_the_provider() -> None:
    http = FakeHttpClient()
    creds = FakeCredentials()

    await _connector(http, creds).refresh_credentials()

    assert creds.forced == [True]
    assert http.requests == []  # refreshing never touches the Gmail API


async def test_404_on_messages_get_is_a_plain_http_error() -> None:
    """Only history.list 404 means 'cursor expired'; a deleted message is not."""
    http = FakeHttpClient()
    http.add("/messages/gone", FakeResponse(404, {}))

    with pytest.raises(httpx.HTTPStatusError):
        await _connector(http).get_message("gone")


# --- strip_html ----------------------------------------------------------


def test_strip_html_drops_tags_scripts_and_decodes_entities() -> None:
    html = (
        "<style>p{color:red}</style><script>alert(1)</script>"
        "<div>Total&nbsp;due: <span>$42.00</span></div><br>"
        "<p>Pay by 1&nbsp;Jan &lt;soon&gt;</p>"
    )

    assert strip_html(html) == "Total due: $42.00\nPay by 1 Jan <soon>"
