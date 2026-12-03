# Connectors
> Last Updated: 2026-06-09
> Status: Active

## Overview
A connector turns an external document source (local folder or Google Drive) into a stream of LangChain `Document` objects ready for chunking and embedding. Each connector owns its own discovery and loading logic; downstream pipeline stages stay source-agnostic.

## Interface
The shared connector protocol lives at `backend/app/connectors/base.py`:

```python
class SourceConnector(Protocol):
    def list_documents(self) -> Iterable[Document]: ...
```

Connectors must:
- Yield LangChain `Document` instances.
- Set `metadata["source"]` to a **logical, source-relative path** (e.g. `"about-me/bio.md"`, not the absolute filesystem path) so downstream storage stays portable across hosts.
- Preserve any extra metadata the loader provides (e.g. `page` from PyPDFLoader).

## Enabled connector: `LocalFolderConnector`

Recursively walks `root_path`, loads supported file types, and yields documents.

| Behaviour | Detail |
|---|---|
| Supported types | `.md`/`.txt` via `TextLoader` (UTF-8); `.pdf` via `PyPDFLoader` (one `Document` per page); `.docx` via `python-docx` (paragraphs + table rows); `.pptx` via `python-pptx` (one `Document` per slide, slide number = page for citations). The set lives once in `SUPPORTED_SUFFIXES` (`connectors/local_folder.py`) and is shared by the watcher and the upload endpoint |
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

## Gmail auth (Phase 3, #72 — disabled by default)

Auth only for now: the sync (#73), bill extraction (#76) and reminders (#77+) build on it. Design and privacy rules: [ADR-009](adr/adr-009-proactive-assistant.md), [proactive-assistant.md](proactive-assistant.md).

| Piece | Detail |
|---|---|
| Enable | `GMAIL_ENABLED=true` (default `false`: every `/gmail/*` route returns `404`) |
| OAuth client | Reuses `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` from the Drive setup; add `http://localhost:8000/gmail/auth/callback` as a second authorised redirect URI in Google Cloud |
| Scope | **Only** `https://www.googleapis.com/auth/gmail.readonly` — the app can read mail and nothing else (a test asserts the URL requests exactly this) |
| Auth URL | `GET /gmail/auth/url` |
| Callback | `GET /gmail/auth/callback?code=...&state=...` exchanges the code and writes the token JSON locally (`0600`); tokens are never returned to the browser |
| Token file | `GMAIL_TOKEN_PATH`, default `.local/gmail-token.json` (gitignored) — separate from the Drive token |
| Status | `GET /gmail/status` → `{connected, reason, token_path, sync}`; `reason` is `null`, `"not_connected"` or `"reauth_required"` |
| Disconnect | `DELETE /gmail` (#82) revokes the grant with Google, deletes the token file and every Gmail-derived row (sync state, facts, reminders); local data is deleted even if the revoke fails |

**Google Cloud setup (one-time, by you):** in the same Google Cloud project as Drive, keep the OAuth consent screen in **Testing** status, add only your own Google account as a test user, and request only the `gmail.readonly` scope. Google expires refresh tokens for Testing-status apps after **7 days**, so expect to reconnect weekly (Phase 3 decision 1). Publishing the consent screen "In production" removes the 7-day limit but triggers Google's verification for this restricted scope; that is a later, optional step.

**Weekly re-auth, handled:** when a refresh fails with Google's `invalid_grant`, nothing crashes. The token file is flagged `reauth_required` (survives restarts), `/gmail/status` reports `connected=false, reason="reauth_required"`, and any Gmail call raises the typed `GmailReauthRequired` until you reconnect through `/gmail/auth/url` again. The sync loop (#73) catches that exception and pauses.

**Settings card (#82):** the Settings page's *Integrations* section has a Gmail card — **Connect Gmail**, connection + last sync, **Sync now**, a prominent **Reconnect Gmail** alert when `reason="reauth_required"` (reminders already found stay visible), and **Disconnect & delete Gmail data** behind a confirm dialog that lists exactly what is removed.

**Seam for #73:** the sync layer depends on the `GmailCredentialsProvider` protocol (`get_access_token`) in `services/gmail_auth.py`, not on the REST service class, so an MCP-backed provider could replace it later (Google's 2027-02-01 note for external agents accessing Workspace data) without touching extraction, reminders or the UI.

## Related
- [Architecture](architecture.md)
- [Development Guide](development-guide.md)
