# Connectors
> Last Updated: 2026-12-03
> Status: Active

## Overview
A connector turns an external document source (local folder or Google Drive) into a stream of LangChain `Document` objects ready for chunking and embedding. Each connector owns its own discovery and loading logic; downstream pipeline stages stay source-agnostic.

Gmail is the exception: it is a read-only *mailbox* connector that feeds bill reminders, not the document store. It is described in [its own section](#gmail-connector-phase-3--m5--read-only-disabled-by-default) below.

## Interface
The shared connector protocol lives at `backend/app/connectors/base.py`:

```python
class SourceConnector(Protocol):
    def list_documents(self) -> Iterable[Document]: ...
```

Connectors must:
- Yield LangChain `Document` instances.
- Set `metadata["source"]` to a **logical, source-relative path** (e.g. `"about-me/bio.md"`, not the absolute filesystem path) so downstream storage stays portable across hosts.
- Preserve any extra metadata the loader provides (e.g. the 0-indexed `page` that `PdfLoader` and `PptxLoader` set).

## Enabled connector: `LocalFolderConnector`

Recursively walks `root_path`, loads supported file types, and yields documents.

| Behaviour | Detail |
|---|---|
| Supported types | `.md`/`.txt` via `TextLoader` (UTF-8, stdlib); `.pdf` via `PdfLoader` on `pypdf` (one `Document` per page, empty pages kept so numbering never shifts); `.docx` via `python-docx` (paragraphs + table rows); `.pptx` via `python-pptx` (one `Document` per slide, slide number = page for citations). The set lives once in `SUPPORTED_SUFFIXES` (`connectors/local_folder.py`) and is shared by the watcher and the upload endpoint. The loaders are small classes in `connectors/local_folder.py`; the LangChain community loaders were removed in #18, and a `.docx`/`.pptx` that would inflate past `MAX_UPLOAD_FILE_MB` is refused before parsing (#258) |
| Recursion | `Path.rglob("*")` over the vault root |
| Hidden folders | Any directory whose name starts with `.` (e.g. `.obsidian`, `.trash`, `.git`) is skipped, along with all its descendants |
| `metadata["source"]` | Path **relative to `root_path`**, overriding the absolute path that loaders set by default |
| Unsupported files | Silently skipped (no exception) |

## Google Drive connector (experimental — disabled by default)

The API schema includes:

```json
{"type": "google_drive", "folder_id": "root"}
```

The Drive connector is fully implemented (real OAuth, token persistence, readonly BFS traversal) but **disabled by default**: `GOOGLE_DRIVE_ENABLED=false` makes every Drive route return `404` until you register your own Google OAuth app and set the credentials. Treat it as experimental — the local-folder path is the supported core:

| Piece | Detail |
|---|---|
| Auth URL | `GET /google-drive/auth/url` builds the Google OAuth browser URL from env config |
| Callback | `GET /google-drive/auth/callback?code=...` exchanges the code and writes token JSON locally |
| Token file | `GOOGLE_DRIVE_TOKEN_PATH` — code default `./workspace/.google-drive-token.json`; `.env.example` overrides to `.local/google-drive-token.json` (keeps tokens out of the document vault); Docker uses `/workspace/.google-drive-token.json` |
| Scope | Google Drive readonly |
| Supported content | Google Docs (exported as plain text), Markdown/plain-text files, PDFs |
| Traversal | Recursive from the configured folder id |

Unsupported Drive MIME types are skipped rather than failing the whole ingest job. The frontend keeps Drive controls compact: connect once, enter a folder id (or use `root`), and start ingest through the same background job/status path as local sources.

## Gmail connector (Phase 3 / M5 — read-only, disabled by default)

> **Experimental.** Built and covered by automated tests (fake Gmail connector, stubbed model, injected clock) plus the real-model extraction eval, but **not yet run end to end against a live Gmail account** (tracked in [#153](https://github.com/sathviktn/personal-copilot/issues/153)). Same status as the Google Drive connector: real code, off by default, use at your own discretion.

Gmail is not a document source: nothing from it is chunked, embedded or added to the RAG store. It feeds the **proactive layer**, which turns bill emails into reminders ([architecture](architecture.md#proactive-layer-phase-3--m5), [design](proactive-assistant.md), [ADR-009](adr/adr-009-proactive-assistant.md)). That is why it has its own protocol (`GmailConnector` in `backend/app/connectors/gmail.py`) instead of implementing `SourceConnector`.

**The four promises** (each is enforced in code and by a test, see [security.md](security.md#7-proactive-layer-gmail--m5)):

| Promise | What it means |
|---|---|
| Read-only | The only OAuth scope ever requested is `https://www.googleapis.com/auth/gmail.readonly`. The app cannot send, label, archive or delete mail. |
| Local-only | Email is fetched from Google and interpreted by the local Ollama model. No third-party LLM or parsing service sees it. Bodies are decoded in memory and never written to disk, the database or a log line. |
| Disabled by default | `GMAIL_ENABLED=false`: every `/gmail/*` route returns `404`, no loop starts, and no Google call is made. |
| Deletable | One action removes the grant, the token file and every Gmail-derived row. |

### Setup

| Piece | Detail |
|---|---|
| Enable | `GMAIL_ENABLED=true`, then restart the backend (the flag is read once at startup) |
| OAuth client | Reuses `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` from the Drive setup; add `http://localhost:8000/gmail/auth/callback` (`GMAIL_REDIRECT_URI`) as an authorised redirect URI in Google Cloud |
| Token file | `GMAIL_TOKEN_PATH`, default `.local/gmail-token.json`, written `0600`, gitignored, separate from the Drive token. The path is relative to the backend's working directory: `backend/.local/` under `make dev-be`, `/app/.local/` inside the Compose container (not on a volume, so recreating the container means reconnecting) |
| Tuning | `GMAIL_INITIAL_LOOKBACK_DAYS` (60), `GMAIL_POLL_INTERVAL_MINUTES` (15), `GMAIL_MAX_GETS_PER_MINUTE` (90) |

**Google Cloud setup (one-time, by you):** keep the OAuth consent screen in **Testing** status, add only your own Google account as a test user, and request only the `gmail.readonly` scope. Publishing the consent screen "In production" would remove the weekly expiry below but triggers Google's verification for this restricted scope; that is a later, optional step. The step-by-step version is in the [demo walkthrough](demo-gmail-reminders.md).

### What the connector reads

`GmailRestConnector` talks to three read-only Gmail API v1 endpoints over the project's `httpx` client (no Google client library):

| Call | Used for |
|---|---|
| `users.messages.list` with `q=newer_than:<N>d` | The first, bounded full sync (and the fallback when the cursor expires) |
| `users.history.list` with `historyTypes=messageAdded` | Every later poll: only mail added since the stored `historyId` |
| `users.messages.get` with `format=full` | Headers plus MIME parts for each new message |

Each message becomes an in-memory `GmailMessage` (id, thread id, sender, subject, received time, label ids, body text). The `text/plain` part wins; an HTML-only message is stripped to visible text. Attachments are ignored (PDF bills are the stretch issue #84). The connector raises three typed errors the sync reacts to: `GmailHistoryExpired` (history `404` → bounded full sync), `GmailRateLimited` (`429`, or a `403` with a rate-limit reason → exponential backoff) and `GmailUnauthorized` (`401` → one forced token refresh per sync, #143). Any other HTTP error is not retried.

### Sync behaviour (`services/gmail_sync.py`)

- **Poll loop.** While `GMAIL_ENABLED=true` the app runs one sync at startup and then every `GMAIL_POLL_INTERVAL_MINUTES`. `POST /gmail/sync` (the card's **Sync now**) runs one immediately; the two never overlap.
- **Not connected is a no-op** (#141). Until a token file exists, each poll returns before touching Gmail or the database, and `POST /gmail/sync` answers `409 Gmail is not connected`. A fresh install therefore shows "Not connected" with no failure line, and after Disconnect & delete nothing is written again until you reconnect, restarts included.
- **Cursor safety.** The `historyId` cursor only advances after every new message was processed. If Ollama is down mid-sync, the next poll fetches the same window again instead of skipping mail. Reprocessing is idempotent (one fact per message, one reminder per bill).
- **Quota.** `messages.get` is throttled to `GMAIL_MAX_GETS_PER_MINUTE` (90 × 60 units = 5,400 of the 6,000 units/user/minute budget).
- **What is written.** Only the single `gmail_sync_state` row: cursor, two timestamps, a status word and an error string built from exception types and message ids, never from message text.

### Weekly reconnect

Google expires refresh tokens after **7 days** for OAuth apps in Testing status, so expect to reconnect weekly (Phase 3 decision 1). This is handled as a state, not a crash: when a refresh fails with `invalid_grant` (either a routine refresh of an expired token, or the one forced refresh a sync makes after Gmail answers 401 because access was revoked at Google, #143), the token file is flagged `reauth_required` (so a restart remembers), `GET /gmail/status` reports `connected=false, reason="reauth_required"`, the sync pauses, and the Settings card shows a **Reconnect Gmail** alert. Reminders already found stay visible and keep firing. Reconnecting through the same OAuth flow clears the flag and the next poll resumes from the stored cursor.

### Disconnect & delete

The Settings card's **Disconnect & delete Gmail data** button (behind a confirm dialog that lists what goes) calls `DELETE /gmail`, which in order:

1. stops the poll loop and any manual sync, and waits for them to unwind;
2. asks Google to revoke the grant (best effort: if Google is unreachable the response says so and points you to myaccount.google.com/permissions);
3. deletes the token file;
4. deletes, in one transaction, every `email_facts` row with `source = 'gmail'` (their reminders go by `ON DELETE CASCADE`) and the `gmail_sync_state` row.

Local data is deleted even when step 2 fails. Request and response shapes are in [api.md](api.md#gmail-endpoints-phase-3-proactive-layer--disabled-by-default); how to verify zero rows remain is in the [demo walkthrough](demo-gmail-reminders.md#8-disconnect--delete).

### Seams

The sync depends on two protocols, not on the REST classes: `GmailCredentialsProvider` (`services/gmail_auth.py`), whose only method is `get_access_token(http_client, *, force_refresh=False)` (`force_refresh=True` is used only after a 401), and `GmailConnector` (`connectors/gmail.py`), whose read methods may raise `GmailUnauthorized` and which offers `refresh_credentials()` for that case. An MCP-backed implementation could replace either without touching extraction, reminders or the UI. That matters because Google's quota documentation describes an MCP requirement for *external AI agents* accessing Workspace data from 2027-02-01 (see the policy note in [proactive-assistant.md](proactive-assistant.md#2-gmail-sync-connectorsgmailpy--servicesgmail_syncpy)).

## Related
- [Architecture](architecture.md)
- [Proactive assistant design](proactive-assistant.md) · [ADR-009](adr/adr-009-proactive-assistant.md)
- [Gmail reminders demo](demo-gmail-reminders.md)
- [Development Guide](development-guide.md)
