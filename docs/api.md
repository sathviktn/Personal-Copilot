# API Reference
> Last Updated: 2026-12-04
> Status: Active

## Overview
The Personal Copilot backend exposes local-first RAG, LLM Wiki, watcher, sources, conversation, Gmail and reminder endpoints over JSON HTTP. There is no authentication (local single-user app; see [security.md](security.md)). All paths are relative to `http://localhost:8000` in local dev.

### Request guards (every route)

Three checks run before any route, so a refused request starts no job and writes nothing (#98, #99, #101):

| Condition | Answer |
|---|---|
| `Host` is not in `ALLOWED_HOSTS` (default `localhost`, `127.0.0.1`, `[::1]`, `backend`; any port, case-insensitive) | `400` `{"detail": "Unknown Host header. ..."}` on every route, reads included (DNS rebinding) |
| `POST`, `PUT`, `PATCH` or `DELETE` with an `Origin` header that is not exactly one of `CORS_ORIGINS` (`Origin: null` always counts as foreign) | `403` `{"detail": "Cross-origin request refused: ..."}`. No `Origin` header (curl, scripts, same-origin tools) is not checked; `GET` and `OPTIONS` are not checked (CORS keeps a foreign page from reading them) |
| `POST /ingest/upload` body over `MAX_UPLOAD_TOTAL_MB` | `413`, see [`POST /ingest/upload`](#post-ingestupload) |

## `GET /health`

Liveness + dependency probe. Always returns `200`; the body's bool fields say what's actually up.

```json
{
  "status": "ok",
  "version": "1.0.1",
  "ollama": true,
  "ollama_version": "0.23.2",
  "db": true,
  "llm_model": "qwen3.5:9b",
  "llm_num_ctx": 8192,
  "hybrid_search": "ok",
  "hybrid_search_error": null,
  "last_background_error": {
    "source": "app.api.ingest",
    "message": "ingest failed for notes: RuntimeError: ...",
    "at": "2026-12-03T05:00:00Z"
  },
  "degraded": true,
  "models": [
    { "role": "embedding", "name": "nomic-embed-text", "present": true },
    { "role": "chat", "name": "qwen3.5:9b", "present": false }
  ],
  "chat": {
    "provider": "ollama",
    "is_local": true,
    "host": null,
    "model": "qwen3.5:9b",
    "model_present": false
  },
  "features": { "gmail": false, "google_drive": false }
}
```

`features` (#256) says which optional integrations are switched on: `gmail` is `GMAIL_ENABLED`, `google_drive` is `GOOGLE_DRIVE_ENABLED`. They are configuration, read on every request, not a probe of Google. The frontend reads them to decide what to ask for: while `gmail` is `false` it sends no `/gmail/*` or `/reminders` request at all, and while `google_drive` is `false` no `/google-drive/*` request (this replaced the build-time `VITE_ENABLE_GOOGLE_DRIVE` switch, which could disagree with the backend).

`ollama_version` comes from Ollama's `/api/version` and is `null` when Ollama is unreachable. The minimum supported Ollama is **0.23**.

`models` (#207) says whether the configured `EMBEDDING_MODEL` and `LLM_MODEL` are pulled, from Ollama's `/api/tags`. An untagged name counts as `:latest`. `present` is `null` when Ollama could not be asked (down, or an unexpected answer), so it never claims a model is missing when it simply could not check. The first-run guide shows a missing model as its `ollama pull <name>` fix.

`chat` (ADR-011, #308) names the chat model's provider: `provider` is `LLM_PROVIDER` (`ollama` or `openai_compatible`), `is_local` whether its address is on this machine, `model` is `LLM_MODEL`, and `model_present` whether the server has it (`null` when it could not be asked or lists no models; an OpenAI-style server is asked through its `GET /models`). `host` names a cloud provider only, so it is `null` until cloud chat models exist; the body never carries a key or the address of a local server. With a provider other than Ollama, `models` lists only the embedding model, since Ollama then serves embeddings only, and the first-run guide's "Chat model" row reads `chat` and offers no `ollama pull`. An older backend leaves `chat` out.

`llm_model` and `llm_num_ctx` echo the configured chat model and context size (`LLM_MODEL`, `LLM_NUM_CTX`), so a smaller hardware tier chosen by `make setup` is visible (#206). They are configuration, not a probe: a model that is not pulled still shows here.

Degraded states (#32) — the API keeps working in these cases, so they used to be invisible:

- `hybrid_search`: `ok`, `disabled` (`HYBRID_SEARCH_ENABLED=false`), or `degraded` when the most recent full-text query failed and retrieval fell back to vector-only. `hybrid_search_error` carries the exception summary. The next successful full-text query sets it back to `ok`.
- `last_background_error`: the latest ERROR logged by a background job (ingest, source sync, watcher, wiki compile) since the server started, or `null`. Request-path errors (`/query`) are excluded; they already reach the caller. Messages are truncated to 300 characters and may include local file paths; the API is bound to localhost.
- `degraded`: `true` when `hybrid_search` is `degraded` or `last_background_error` is less than 15 minutes old. The sidebar health dot turns amber and its tooltip explains why.

## `POST /ingest`

Queues a raw document re-index. Returns immediately; the actual work runs as a FastAPI `BackgroundTask`.

```json
{
  "source": {
    "type": "local",
    "folder_path": "/abs/path/to/workspace"
  }
}
```

```json
{"status": "started"}
```

**Folder allowlist (#25):** a local `folder_path` must resolve (after following symlinks and `..`) to somewhere inside `ALLOWED_INGEST_ROOTS` — by default `DOCS_FOLDER` plus the user's home directory. Anything else returns `403` and no job starts. Inside an allowed folder, individual files that are symlinks pointing outside it are skipped.

Google Drive ingestion uses the same endpoint with a typed source payload:

```json
{
  "source": {
    "type": "google_drive",
    "folder_id": "root"
  }
}
```

```bash
curl -X POST http://localhost:8000/ingest \
  -H 'content-type: application/json' \
  -d '{"source": {"type": "local", "folder_path": "./workspace"}}'
```

## `POST /ingest/upload`

Multipart upload used by the chat's "Add files" / "Add folder" pickers. Form fields: `files` (repeated), `relative_paths` (repeated, paired with `files`), `folder_label`, and optional `chunk_size` / `chunk_overlap` in **characters**. Omit the chunk fields to use the server defaults (`CHUNK_SIZE` / `CHUNK_OVERLAP`); the UI sends them only when the user set an override in Settings (#160). `chunk_overlap >= chunk_size` returns `400`. Unsafe paths, unsupported formats and files over `MAX_UPLOAD_FILE_MB` are not errors: they appear as `failed` rows in the job's `files`. Returns `{"status": "started"}`; `409` while another ingest runs.

Whole-request caps (#101): more than `MAX_UPLOAD_FILES` files (default 1000), or a request body over `MAX_UPLOAD_TOTAL_MB` (default 200; the whole multipart body, form overhead included), returns `413` with a sentence in `detail` that the UI shows as is. The size cap is checked on `Content-Length` before the body is read, and by counting bytes for a chunked body; the count cap before the temp folder is created. Either way nothing is staged and `/ingest/status` is not left `running`. For a bigger folder, add it as a source by path (`POST /sources`): nothing is uploaded.

## `GET /ingest/defaults`

The server's chunking defaults, in characters. The Settings page reads them so its defaults can never drift from the backend (#160). Folders added under Sources, the watcher and `POST /ingest` always use these values.

```json
{"chunk_size": 400, "chunk_overlap": 50}
```

## `GET /ingest/status`

Snapshot of the current (or last) `POST /ingest` / `POST /ingest/upload` job; the UI polls it once a second.

```json
{
  "state": "partial",
  "progress": 100,
  "folder_label": "Selected files",
  "documents": 2,
  "documents_done": 3,
  "chunks": 4,
  "failed": 1,
  "files": [
    {"file_path": "a.md", "status": "ingested", "chunks": 2, "error": null},
    {"file_path": "b.md", "status": "ingested", "chunks": 2, "error": null},
    {"file_path": "photo.png", "status": "failed", "chunks": 0, "error": "Unsupported file type"}
  ],
  "error": null
}
```

`state` is one of:

| State | Meaning |
|---|---|
| `idle` | No job has run since the server started. |
| `running` | A job is in progress; `progress` is 0–100. |
| `done` | Finished; every file was added. |
| `partial` | Finished; at least one file was added and at least one skipped or failed. Not an error: `documents` is the number added, `failed` the number skipped (#160). |
| `error` | Finished with nothing added (`error` is e.g. `"None of the 3 file(s) could be added"`), or the job itself failed. |

## Google Drive Endpoints (experimental — disabled by default)

Google Drive support is real (OAuth + readonly connector) but ships disabled: all Drive routes return `404` until `GOOGLE_DRIVE_ENABLED=true` and you supply your own Google OAuth app credentials. Configure these env vars first:

```env
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=http://localhost:8000/google-drive/auth/callback
GOOGLE_DRIVE_TOKEN_PATH=.local/google-drive-token.json
```

The code default for the token path is `./workspace/.google-drive-token.json`; the sample `.env.example` overrides it to `.local/google-drive-token.json` so tokens never sit inside the ingested document vault. Docker overrides it again to `/workspace/.google-drive-token.json` inside the container.

`GET /google-drive/auth/url` returns the browser URL used to start OAuth. The URL includes the client ID, redirect URI, readonly Drive scope, and a server-generated `state`; it never includes the client secret.

```json
{
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."
}
```

`GET /google-drive/auth/callback?code=...` exchanges Google's callback code and writes the returned token JSON to `GOOGLE_DRIVE_TOKEN_PATH`. The response confirms persistence without returning access or refresh tokens.

```json
{
  "status": "authenticated",
  "token_saved": true,
  "token_path": "./workspace/.google-drive-token.json"
}
```

`GET /google-drive/status` lets the frontend check whether a local Drive token has already been saved.

```json
{
  "connected": true,
  "token_path": "./workspace/.google-drive-token.json"
}
```

## Gmail Endpoints (Phase 3 proactive layer — disabled by default)

Read-only Gmail access for the proactive layer ([ADR-009](adr/adr-009-proactive-assistant.md), [design](proactive-assistant.md), [connector notes](connectors.md#gmail-connector-phase-3--m5--read-only-disabled-by-default)). Every `/gmail/*` route returns `404 {"detail": "Gmail integration is disabled"}` until `GMAIL_ENABLED=true`. The OAuth scope is only `gmail.readonly`; the client ID/secret are shared with Drive, the token file is separate:

```env
GMAIL_ENABLED=false
GMAIL_REDIRECT_URI=http://localhost:8000/gmail/auth/callback
GMAIL_TOKEN_PATH=.local/gmail-token.json
GMAIL_INITIAL_LOOKBACK_DAYS=60
GMAIL_POLL_INTERVAL_MINUTES=15
GMAIL_MAX_GETS_PER_MINUTE=90
```

```http
GET    /gmail/auth/url                        -> {"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."} + state cookie
GET    /gmail/auth/callback?code=...&state=... -> {"status": "authenticated", "token_saved": true, "token_path": "..."}
GET    /gmail/status                          -> connection + sync state (below)
POST   /gmail/sync                            -> 202 {"status": "started"} | 409 not connected / already running
DELETE /gmail                                 -> 200 disconnect & delete summary (below)
```

`GET /gmail/auth/url` builds the Google consent URL (`scope=gmail.readonly`, `access_type=offline`, `prompt=consent`) and sets an HttpOnly, `SameSite=Lax` cookie `gmail_auth_state` holding a random CSRF `state`. It answers `400` naming the missing variables when `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` or `GMAIL_REDIRECT_URI` is unset.

`GET /gmail/auth/callback` is where Google redirects the browser. It compares `state` with the cookie (`400 {"detail": "Invalid Gmail OAuth state"}` on a mismatch or a missing cookie), exchanges the code, writes the token JSON to `GMAIL_TOKEN_PATH` with mode `0600`, and makes sure the poll loop is running. Tokens are never in the response. A failed exchange is `502 {"detail": "Gmail token exchange failed"}`. The cookie is scoped to the host name, so open the app on `localhost` (the host in `GMAIL_REDIRECT_URI`), not `127.0.0.1`, or the callback cannot see it.

`GET /gmail/status` reports the connection (`reason` is `null`, `"not_connected"`, or `"reauth_required"` — Google's "Testing" OAuth status expires refresh tokens weekly, so the UI offers **Reconnect Gmail**) and the sync cursor row (#73). The `historyId` itself is never exposed, only whether one exists.

```json
{
  "connected": true,
  "reason": null,
  "token_path": ".local/gmail-token.json",
  "sync": {
    "status": "idle",
    "history_id_present": true,
    "last_full_sync_at": "2026-12-03T09:00:00Z",
    "last_partial_sync_at": "2026-12-03T09:15:00Z",
    "last_error": null,
    "is_syncing": false
  }
}
```

`sync.status` is `idle` / `syncing` / `error`. `sync.last_error` never contains email text: it is `"reauth_required"` while the poll loop is paused for a reconnect; `"<ExceptionType> while processing message <id>"` when the pipeline failed on one message (for example Ollama was down); the exception type and HTTP error text (first 300 characters) for a Gmail API failure; a fixed `"GmailUnauthorized: Gmail rejected the access token (HTTP 401)"` when a second 401 arrives in one sync (#143; the token never appears); and `"<ExceptionType> during Gmail sync"` for anything else. Nothing is recorded while no account is connected (#141): the row does not exist until the first sync after a connect. `sync.is_syncing` (#82) is live — true while a scheduled or manual sync runs in this process — whereas `sync.status` is the stored row and can read `syncing` after a crash.

`POST /gmail/sync` runs one sync immediately in the background and returns `202 {"status": "started"}`. It returns `409` with `{"detail": "Gmail is not connected"}` when no account is linked (#141), and `409` with `{"detail": "Gmail sync already running"}` when a sync (manual or scheduled) is in progress; neither records a sync failure. While no account is linked the scheduled poll is a no-op too: no Gmail call, no `gmail_sync_state` row. A `reauth_required` token counts as linked, so that state is still recorded. Sync failures do not change the `202` response: they land in `sync.status` / `sync.last_error`. The first run is a bounded full sync (`newer_than:<GMAIL_INITIAL_LOOKBACK_DAYS>d`, throttled to `GMAIL_MAX_GETS_PER_MINUTE` `messages.get` calls); later runs are `history.list` partial syncs, and a stale cursor (Gmail 404) falls back to the full sync. When `GMAIL_ENABLED=true` the app also syncs once at startup and then every `GMAIL_POLL_INTERVAL_MINUTES` for the lifetime of the process.

Each new message is decoded in memory and handed to the pipeline (`services/gmail_pipeline.py`): pre-filter → local LLM extraction → validators → `email_facts` upsert + reminder planning. The sync itself writes only the cursor, timestamps and status; the pipeline writes one fact and at most one reminder per bill; the body is never written anywhere. The cursor advances only when every message in the run was processed, so a failed run is retried in full by the next one. The resulting reminders are read through the [Reminders endpoints](#reminders-endpoints).

`DELETE /gmail` (#82) is **Disconnect & delete Gmail data**. In order, it stops the poll loop and any manual sync (waiting for them to unwind), revokes the grant with Google (`POST https://oauth2.googleapis.com/revoke` with the refresh token, falling back to the access token), deletes the token file, and deletes every Gmail-derived row in one transaction: the `gmail_sync_state` row and all `email_facts` with `source = 'gmail'` (their reminders cascade). It always returns `200`:

```json
{
  "revoked": true,
  "revoke_error": null,
  "facts_deleted": 3,
  "reminders_deleted": 2,
  "token_deleted": true
}
```

Revocation is best-effort. When Google is unreachable or rejects the token, local data is still deleted, `revoked` is `false`, and `revoke_error` says why without echoing the token (e.g. `"ConnectError: could not reach Google to revoke"`, `"Google revoke endpoint returned HTTP 400"`); the user can remove access at myaccount.google.com/permissions. With no token file, nothing is revoked and `revoke_error` is `null`. The poll loop stays stopped until a successful `/gmail/auth/callback` restarts it.

## `POST /wiki/compile`

Queues an immediate LLM Wiki compile over currently indexed raw chunks. The compiler stores generated pages as `namespace="wiki"` chunks in pgvector.

```json
{"status": "started", "pages": 0, "chunks": 0}
```

## `GET /wiki/status`

Returns the wiki compiler lifecycle state, plus whether the wiki is behind the raw documents (#52).

```json
{
  "state": "done",
  "pages": 4,
  "chunks": 12,
  "last_compiled_at": "2026-06-09T12:00:00+00:00",
  "error": null,
  "stale": true,
  "raw_updated_at": "2026-06-10T08:30:00Z",
  "wiki_updated_at": "2026-06-09T12:00:00Z"
}
```

`raw_updated_at` / `wiki_updated_at` are the newest `indexed_at` of `raw` / `wiki` chunks, read from Postgres, so they survive restarts (unlike `last_compiled_at`, which is in-memory). `stale` is `true` when raw documents exist and either changed after the last compile or no wiki was ever built; `null` if the database could not be read. It is also `true` when wiki pages exist without the corpus index: removing a document (source sync, watcher, disconnect) deletes its wiki page and the index that lists it (#175), so the wiki stays stale until the next compile. With auto-compile off (the default), the sidebar shows a hint under **Compile wiki** while `stale` is true.

## Watcher Endpoints

The folder watcher can still be controlled manually, but successful local-folder ingests now auto-start it for that folder. The watcher only reprocesses changed or deleted supported files, and coalesces them: changes seen across polls are queued and handled as one batch once the folder has been quiet for the debounce window (a bulk edit of 50 files is one batch job, files processed sequentially). One debounced wiki rebuild per batch follows only when `WIKI_AUTO_COMPILE_ENABLED=true`. It accepts external document folders and this repo's gitignored `workspace/` folder; it rejects application source folders so README/docs changes do not get treated as personal knowledge.

```http
POST /watcher/start
POST /watcher/stop
GET  /watcher/status
```

```json
{
  "state": "running",
  "folder_path": "./workspace",
  "last_event_path": "workspace/about-me/bio.md",
  "error": null
}
```

Watcher events re-ingest raw documents. A file inside a source folder is written as that source's file (same path and `source_id` as its sync; innermost source for nested ones), retried on a later poll while that source syncs or is being deleted (#264), and a file in no source is indexed relative to the watched folder with no source (#260, [ingestion-pipeline.md](ingestion-pipeline.md)). A debounced wiki rebuild is scheduled afterwards only when `WIKI_AUTO_COMPILE_ENABLED=true` (default `false`); otherwise refresh the wiki with `POST /wiki/compile`.

## Sources Endpoints

A "source" is a durable, named connection to a document location (local
folder or Google Drive folder) — distinct from `POST /ingest` above,
which is a one-off action with no persisted identity. Sources survive
restarts, sync independently in the background, and own the chunks they
produced, so refreshing or deleting one never touches another's data.

```http
POST   /sources              {"label", "source": {...}}  -> 201 summary (403 if outside ALLOWED_INGEST_ROOTS, 404 for a Drive source while Drive is disabled)
GET    /sources              -> {"sources": [...]}
POST   /sources/{id}/sync    -> 200 summary (409 if already syncing or being deleted, 403 if outside ALLOWED_INGEST_ROOTS, 404 for a Drive source while Drive is disabled)
DELETE /sources/{id}         -> 204 (chunks cascade; 409 while the source syncs)
```

Every `/sources/{id}` route answers `404 {"detail": "Source not found"}` for
an unknown **or malformed** id (#259).

```json
{
  "id": "…",
  "type": "local",
  "label": "Work notes",
  "detail": "/Users/sat/work",
  "status": "done",
  "progress": 100,
  "documents": 12,
  "chunks": 143,
  "error": null,
  "last_synced_at": "2026-07-20T08:46:53Z",
  "created_at": "2026-07-20T08:46:53Z"
}
```

- `status` is `idle` | `syncing` | `done` | `error`. A sync where some
  files failed to embed reports `error` (with a count + reason), not
  `done` — a source is never silently marked healthy when it isn't.
- One request at a time per source (#259). A sync claims the source
  before it does anything else, so of two simultaneous `sync` requests one
  starts and the other gets `409`. `DELETE` while the source syncs is
  refused with `409 {"detail": "This source is syncing. Wait for it to
  finish, then delete it."}`: deleting under a running sync would leave the
  passages it keeps writing, owned by no source. Wait for `done` or
  `error`, then delete. A sync requested while a delete runs also gets
  `409`.
- A file in a local source that is a symlink pointing **outside** the
  source folder is never read (#259). It is skipped and reported, the rest
  of the folder is ingested, and the source ends in `error` with a message
  such as `1 of 3 file(s) skipped: outside.md (link points outside the
  folder)`. A link to a file inside the folder is ingested as usual.
- `error` names files relative to the source folder; the source folder's
  own path is removed from loader and filesystem messages, and a skipped
  link is named by its name in the folder, never by its target. The same
  text reaches the MCP `list_sources` tool.
- v1 scope: sources sync on demand (creation, or the manual `sync`
  endpoint) — there is no per-source watcher. The global watcher
  (`/watcher/*`) follows the folder it watches; a change to a file inside a
  source folder updates that source's rows (#260). While it writes, the
  source answers `409` to `sync` and `DELETE`, as during a sync.

## Indexed Files Endpoints

Read-only view of what the knowledge base holds (#183), behind the
Knowledge base panel's **Indexed files** view. No token: these routes only
show text that `/query` could already cite, and only for the user's own
documents (`raw` chunks). Documents are named by the path a citation uses;
generated `wiki/...` pages appear only as `has_wiki_page` and answer 404 if
asked for directly. No body carries an id, source id or embedding.

```http
GET /knowledge/summary                                        -> counts + wiki state
GET /knowledge/files                                          -> {"files": [...]} by path
GET /knowledge/files/passages?file_path=&offset=0&limit=20    -> one page of passages (404 if not indexed)
```

`GET /knowledge/summary`:

```json
{
  "files": 2,
  "passages": 3,
  "wiki": {"state": "up_to_date", "pages": 1, "compiled_at": "2026-12-01T09:10:00Z"},
  "contextual_retrieval": {"enabled": false, "files_with_context": 0}
}
```

- `wiki.state` is `not_compiled` (no wiki yet) | `stale` | `up_to_date`.
  "Stale" is the `/wiki/status` rule: documents changed after the last
  compile, or a deletion removed the corpus index (#52, #175).
- `wiki.pages` excludes the corpus index; `compiled_at` is the last compile.
- `contextual_retrieval.enabled` is `CONTEXTUAL_RETRIEVAL_ENABLED` now (it
  applies to the next ingest); `files_with_context` counts documents indexed
  with situating lines (#169). Below `files` while enabled means some
  documents were indexed before the flag was turned on: sync their source.

`GET /knowledge/files`:

```json
{
  "files": [
    {"file_path": "notes/gym.md", "passages": 2, "indexed_at": "2026-12-01T09:00:00Z", "has_wiki_page": true},
    {"file_path": "reports/q3.pdf", "passages": 1, "indexed_at": "2026-12-01T09:00:00Z", "has_wiki_page": false}
  ]
}
```

- `indexed_at` is the newest passage's time: when the file was last
  (re-)indexed. A path indexed by two sources is listed once. Not paged:
  one row per document.

`GET /knowledge/files/passages?file_path=notes/gym.md&limit=2`:

```json
{
  "file_path": "notes/gym.md",
  "total": 2,
  "offset": 0,
  "limit": 2,
  "passages": [
    {"page_number": 1, "chunk_index": 0, "text": "Current squat working weight is 92.5 kg for five sets of five."},
    {"page_number": 1, "chunk_index": 1, "text": "Deload every sixth week."}
  ]
}
```

- Reading order: page, then passage. `offset` ≥ 0; `limit` 1–100 (default
  20); out-of-range values are `422`. An `offset` past the end returns an
  empty `passages` list with the real `total`.
- `file_path` is a query parameter because paths contain slashes. A path
  that is not an indexed document (including any `wiki/...` page) is
  `404 {"detail": "File is not indexed"}`.
- A file deleted from a source folder disappears after the next sync (#175).

## Conversation Endpoints

Chats persist in PostgreSQL so a page refresh restores history. Plain
CRUD — no LLM-managed memory (see docs/research.md, MemGPT entry).

```http
POST   /conversations                      {"title": "optional"}  -> 201 summary
GET    /conversations                      -> {"conversations": [...]} newest-activity first
GET    /conversations/{id}                 -> full message history
POST   /conversations/{id}/messages        {"role", "content", "sources?", "trace_id?"} -> 201 message
DELETE /conversations/{id}                 -> 204 (messages and linked answer traces cascade)
```

- `role` is `"user"` or `"assistant"` only; other roles are rejected with 422.
- The first user message auto-titles an untitled chat (truncated to 60 chars).
- `sources` stores the citation payload of assistant turns for redisplay.
- `trace_id` (assistant turns only): the `trace_id` the answer came back with. It links that answer trace (#184) to the new message and this conversation, so deleting the chat deletes the trace. An unknown or already-linked id is ignored; the message is saved either way.

## Reminders Endpoints

Bill reminders planned from Gmail facts ([ADR-009](adr/adr-009-proactive-assistant.md), [design §5–6](proactive-assistant.md), #79). Like `/gmail/*`, every `/reminders` route returns `404` (`"Gmail integration is disabled"`) while `GMAIL_ENABLED=false` (#256): the check runs per request, so it follows the setting without a restart. If Gmail is switched off after reminders were planned, the rows stay in the database untouched (switch Gmail back on to see them, or clear them with `DELETE /admin/reminders`). Each item is a reminder joined with the `email_facts` row that grounds it, so the UI can show the evidence quote and open the original email.

```http
GET   /reminders                              -> {"reminders": [...]} ordered by remind_at (every state except dismissed)
GET   /reminders?state=due&state=needs_review -> filter; repeat the param or comma-separate (?state=due,needs_review)
PATCH /reminders/{id}                         {"action": ...} -> 200 updated reminder
```

```json
{
  "id": "4f0c…",
  "fact_id": "a81e…",
  "title": "Southbank Energy: AUD 184.20 due 18 Dec 2026 (autopay)",
  "state": "scheduled",
  "due_date": "2026-12-18",
  "remind_at": "2026-12-16T22:00:00Z",
  "snooze_until": null,
  "overdue": false,
  "is_autopay": true,
  "payee": "Southbank Energy",
  "amount": "184.20",
  "currency": "AUD",
  "confidence": "high",
  "evidence": "Total amount due: $184.20 by 18 December 2026",
  "sender": "billing@southbank.example.com.au",
  "subject": "Your December bill",
  "received_at": "2026-12-01T03:00:00Z",
  "gmail_message_id": "18c2…",
  "gmail_thread_id": "18c1…",
  "user_confirmed_at": null,
  "user_edited_at": null,
  "created_at": "2026-12-01T03:00:05Z",
  "updated_at": "2026-12-01T03:00:05Z"
}
```

- `state` is `needs_review` | `scheduled` | `due` | `done` | `dismissed` | `snoozed`. An unknown `?state=` value is a `422`.
- `amount` is a decimal **string** with two places so money never passes through a float; `payee`/`amount`/`currency` are `null` when the extractor couldn't read them.
- `remind_at` is `REMINDER_LEAD_DAYS` before `due_date` at `REMINDER_TIME_OF_DAY` in `REMINDER_TIMEZONE` (default 09:00 Melbourne, the day before), returned in UTC. For a `needs_review` reminder with no due date, `due_date` is the day the email arrived and `remind_at` is when it was planned.
- `overdue` means the due date had already passed (by the local date) when the reminder was last planned, confirmed or edited.
- `user_confirmed_at`, `user_edited_at` (UTC ISO or `null`, #145): set when the user confirms or edits the reminder. Once either is set, re-extraction of the email (a full-sync fallback, or a duplicate notice for the same bill) no longer changes the reminder or its bill fields.

`PATCH /reminders/{id}` takes one action, discriminated on `action`; unknown fields are rejected:

| `action` | Body | Allowed from | Result |
|---|---|---|---|
| `confirm` | — | `needs_review` | `scheduled`, or `due` if `remind_at` has passed or the bill is overdue. `409` if the bill has no due date yet (edit it first). |
| `edit` | any of `payee`, `amount`, `currency` (ISO 4217, case-insensitive), `due_date` | `needs_review`, `scheduled`, `due`, `snoozed` | Corrects the email fact, then recomputes `title`, `remind_at`, `overdue` and the dedupe key. `scheduled`/`due` are re-evaluated; `needs_review` and `snoozed` keep their state. `409` if the edited bill matches another reminder. |
| `done` | — | `needs_review`, `scheduled`, `due`, `snoozed` | `done` (terminal); clears `snooze_until`. |
| `dismiss` | — | `needs_review`, `scheduled`, `due`, `snoozed` | `dismissed` (terminal); hidden from the default list. |
| `snooze` | `snooze_until` (ISO-8601 **with** offset) | `scheduled`, `due`, `snoozed` | `snoozed`; the scheduler flips it back to `due` once `snooze_until` passes. `422` if it isn't in the future or has no offset. |

```json
{"action": "edit", "amount": "199.95", "due_date": "2027-01-15"}
{"action": "snooze", "snooze_until": "2026-12-05T22:00:00Z"}
```

`confirm` and `edit` also mark the reminder and its email fact as user-owned (`user_confirmed_at` / `user_edited_at`, #145). `done`, `dismiss` and `snooze` do not.

Errors: `404 {"detail": "Reminder not found"}` for an unknown id; `409` with a readable `detail` (e.g. `"Cannot confirm a reminder that is 'done'; confirm is allowed from: needs_review"`) for a transition the state machine forbids; `422` for a malformed body. The row is locked for the update, so the scheduler tick can't race a user action.

## `POST /query`

Embeds the question (or, with `HYDE_ENABLED=true`, an LLM-generated hypothetical answer passage), retrieves wiki chunks first, and asks the local LLM (`qwen3.5:9b` by default) to answer using only retrieved context. Retrieval is hybrid by default (`HYBRID_SEARCH_ENABLED=true`): the pgvector cosine ranking is fused with a Postgres full-text ranking via Reciprocal Rank Fusion, so exact identifiers match even when embedding similarity is weak. If the wiki layer is empty or refuses, the API falls back to raw chunks. If the answer still is not in context, it returns the exact refusal sentence.

Retrieved chunks are treated as **untrusted data** (#27): each is wrapped in a `<document index source>` block inside one `<context>` block, look-alike delimiter tags inside chunk text (or chat history) are neutralised, and the system prompt tells the model never to follow instructions found inside a document. The golden-set eval includes a hostile document that orders the assistant to answer with a canary string; the canary must never appear and the refusal/grounding contract must hold.

```json
{
  "question": "What are Robin's skills?",
  "mode": "medium"
}
```

```json
{
  "answer": "Robin's skills include Python, TypeScript, React, FastAPI, ...",
  "sources": [
    {
      "file_path": "about-me/bio.md",
      "namespace": "raw",
      "page_number": 1,
      "chunk_index": 0,
      "score": 0.82,
      "passages": 2
    }
  ],
  "trace_id": "6f1c2d3e-8a4b-4c5d-9e6f-0a1b2c3d4e5f"
}
```

`trace_id` names this answer's trace (#184; read it with `GET /admin/traces/{id}`), or is `null` when tracing is off (`TRACE_RETENTION_DAYS=0`). Send it back with the saved assistant message to link the two.

`sources` lists cited **files**, not chunks (#157); the model still reads every retrieved chunk. The rule (`app/services/citations.py`):

1. Each chunk cites its file. A wiki chunk cites the raw document its page was compiled from (`wiki/<path>` → `<path>`), with `namespace: "wiki"` and `page_number`/`chunk_index` set to `null` (they would index the generated page, not your file).
2. One entry per file: the best passage's `score` and location, and `passages` = how many retrieved chunks came from it.
3. Kept in retrieval order (hybrid RRF rank, current-chat uploads first); not re-sorted by `score`.
4. The wiki corpus index (`wiki/index.md`, no single origin) is cited only when no original document is.
5. After the top file, a file is dropped when its score is below `RETRIEVAL_MIN_SCORE` (0.5) or more than `CITATION_SCORE_MARGIN` (0.15) under the best score among cited files. The first file is always kept; a refusal has no sources.
6. **Except a file the answer used** (#234): a file with a passage containing one of the answer's *anchors* is kept whatever its score. An anchor is a specific token of the answer that the question does not contain: a number of two or more characters (`400`, `15.1`, `N4`), a joined identifier (`restart-worker`), a capitalised word that does not start a sentence (`Narita`), or a month or weekday together with its number (`3 April`, `May 2027`). This is what lets a two-file answer cite its second file when that file scores well below the first. No model call is involved.

| Field | Type | Default | Constraints |
|---|---|---|---|
| `question` | string | required | |
| `mode` | `"fast"` \| `"medium"` \| `"high"` | `"medium"` | sets top-k: 5 / 10 / 20 |

## `POST /query/stream`

The same question, answered token by token as **Server-Sent Events** (#167). The body is the `POST /query` body; routing, prompt, mode settings, `reasoning=False`, the shared `LLM_NUM_CTX` and the citation rule are the same code path, so the final answer equals what `POST /query` returns. `POST /query` is unchanged and remains the API for scripts, tests and the eval. The chat UI uses the stream and falls back to `POST /query` only if the stream cannot start.

Response: `200`, `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no` (tells nginx-style proxies not to buffer). An invalid body is a `422` like `/query`. Each event is one `event:` line and one JSON `data:` line:

| Event | Data | When |
|---|---|---|
| `status` | `{"stage": "searching" \| "searching_again" \| "answering"}` | Before the first token: `searching` once; `searching_again` before each agentic search with a rewritten query (only with `AGENTIC_RETRIEVAL_ENABLED`, Medium and High, #171); `answering` before each answer call (it can repeat; treat it as idempotent). A client should ignore a stage it does not know |
| `token` | `{"text": "..."}` | A text delta to append |
| `done` | `{"answer": "...", "sources": [...], "trace_id": "..." \| null}` | Last event on success. Exactly the `POST /query` response; `answer` is authoritative (replace the streamed text with it) and `sources` arrive only here |
| `error` | `{"message": "..."}` | Last event on failure (e.g. Ollama stopped). Tokens already sent stay; the exception text is only logged server-side |

```text
event: status
data: {"stage": "searching"}

event: status
data: {"stage": "answering"}

event: token
data: {"text": "The bike chain is"}

event: token
data: {"text": " cleaned every 300 km."}

event: done
data: {"answer": "The bike chain is cleaned every 300 km.", "sources": [{"file_path": "bike.md", "namespace": "raw", "page_number": null, "chunk_index": 0, "score": 0.71, "passages": 1}], "trace_id": "6f1c2d3e-8a4b-4c5d-9e6f-0a1b2c3d4e5f"}
```

**Refusals are never streamed in part.** The refusal is one exact sentence with no sources (#13), so the server holds the opening of every answer back while it could still be that sentence (compared after the same normalisation `/query` uses: case, quotes, curly apostrophe, trailing full stop). As soon as the text diverges, everything held is sent in one `token` and the rest streams normally; this costs a few tokens of delay, not the whole answer. Consequences:

- A greeting, or a question where retrieval finds nothing, is a single `done` with no model call.
- If the wiki tier's answer is the refusal it is discarded silently and the raw tier streams; the user never sees the wiki refusal.
- If the final answer is the refusal it arrives once, in `done`, with `sources: []`, and no `token` events.

Closing the connection (the UI's **Stop** button) cancels the request, which stops generation in Ollama. The answer's trace is then recorded with `outcome: "stopped"`.

```bash
curl -N -X POST http://localhost:8000/query/stream \
  -H 'content-type: application/json' \
  -d '{"question": "How often is the bike chain cleaned?", "mode": "fast"}'
```

## Admin / System Endpoints (disabled by default)

For testing and operations: inspect what the app holds, clear one kind of data, or reset everything. **In the UI only the owner's admin page at `/#admin` calls these (#185)**, with a token typed into the page; see `docs/security.md` §8 for its token rules. Interactive docs for every endpoint (grouped by tag, with an **Authorize** button for the admin token) are at `/docs`; the machine-readable schema is `/openapi.json`.

**Access, in this order:**

| Condition | Answer |
|---|---|
| `ADMIN_API_ENABLED=false` (default), or `ADMIN_API_TOKEN` shorter than 24 characters | `404` on every `/admin/*` route |
| Enabled, `X-Admin-Token` header missing or wrong | `401 {"detail": "Invalid admin token"}` |
| Enabled, header equals `ADMIN_API_TOKEN` | the route runs |

| Method | Path | Does | Returns |
|---|---|---|---|
| `GET` | `/admin/stats` | Count everything | `conversations`, `messages`, `sources`, `chunks` and `files` per namespace (`raw`, `wiki`), `email_facts`, `reminders`, `traces`, `jobs` (`ingest`, `wiki`, `watcher` states) |
| `GET` | `/admin/config` | Effective settings | every setting as the server sees it; secrets, tokens and the DSN password shown as `***` |
| `GET` | `/admin/files?namespace=raw\|wiki` | Indexed files | `files[]` of `{file_path, namespace, chunks}` |
| `GET` | `/admin/chunks?file_path=&namespace=&limit=` | Read indexed text | `chunks[]` in reading order (`limit` 1–500, default 50); never the embedding. Use `namespace=wiki` with a `wiki/...` path to read a compiled page |
| `GET` | `/admin/traces?limit=&conversation_id=` | Recent answer traces, newest first | `traces[]` of summaries: `id`, `created_at`, `question`, `mode`, `streamed`, `outcome`, `answer_tier`, `refused`, `wiki_refused`, `total_ms`, `first_token_ms`, `passages` and `cited` counts, `conversation_id`, `message_id` (`limit` 1–500, default 50) |
| `GET` | `/admin/traces/{id}` | One full answer trace | see [Answer traces](#answer-traces) below; `404` if unknown |
| `GET` | `/admin/conversations?limit=&offset=` | Every chat, most recently active first (#185) | `conversations[]` of `{id, title, created_at, updated_at, message_count, last_message_at}` (`last_message_at` is `null` for an empty chat) and `total`, the count of all chats (`limit` 1–500, default 50; `offset` ≥ 0) |
| `GET` | `/admin/conversations/{id}` | One chat, every turn (#185) | `{id, title, created_at, updated_at, messages[]}`; each message is `{id, role, content, sources, created_at, trace_id}`: `sources` are the citations stored with the turn (same shape as `/query`'s), `trace_id` the linked answer trace or `null`; `404 {"detail": "Conversation not found"}` if unknown |
| `DELETE` | `/admin/conversations` | Clear all chat history | `{conversations, messages, traces}` removed; every answer trace goes, linked to a chat or not. Never refused for a running job: no job writes chats |
| `DELETE` | `/admin/index?namespace=raw\|wiki\|all` | Clear the index (`namespace` required) | `{chunks, sources}` removed; `all` also forgets the sources. `409` while an ingest, wiki compile or source sync is running, for every namespace |
| `DELETE` | `/admin/reminders` | Clear bill facts, reminders and the Gmail sync cursor | `{email_facts, reminders}` removed; the Gmail token file is kept. `409` while a Gmail sync is running |
| `POST` | `/admin/reset` | Everything above in one transaction | counts for all seven (`traces` included); `409` while an ingest, wiki compile, source sync or Gmail sync is running |

A refused call answers `409 {"detail": "Cannot <action> while a job is running: <jobs>"}` (for example `Cannot clear the index while a job is running: ingest`) and deletes nothing; the admin page shows that text as it comes (#230).

A reset deletes data, not schema: no restart is needed and the next request works. OAuth token files are never touched (use `DELETE /gmail` to disconnect Gmail).

```bash
# Enable (backend environment), then restart the backend:
#   ADMIN_API_ENABLED=true
#   ADMIN_API_TOKEN=<24+ characters, e.g. the output of: openssl rand -hex 24>
curl -H "X-Admin-Token: $ADMIN_API_TOKEN" http://localhost:8000/admin/stats
curl -X POST -H "X-Admin-Token: $ADMIN_API_TOKEN" http://localhost:8000/admin/reset
curl -X DELETE -H "X-Admin-Token: $ADMIN_API_TOKEN" "http://localhost:8000/admin/index?namespace=wiki"
```

### Answer traces

Every question asked through `POST /query` or `POST /query/stream` records one trace (#184): why the answer came out the way it did. Both endpoints record it in the same code path, so they cannot drift. A trace is written in the background after the answer; a failed write is logged and dropped and never affects the answer.

```json
{
  "id": "6f1c2d3e-8a4b-4c5d-9e6f-0a1b2c3d4e5f",
  "created_at": "2026-12-04T09:00:00Z",
  "question": "How often is the bike chain cleaned?",
  "mode": "fast",
  "top_k": 5,
  "streamed": true,
  "outcome": "answered",
  "answer_tier": "raw",
  "refused": false,
  "wiki_refused": true,
  "error": null,
  "tiers": [
    {"tier": "wiki", "passages": 1, "result": "refused"},
    {"tier": "raw", "passages": 2, "result": "answered", "rounds": [
      {"round": 1, "verdict": "insufficient", "search_query_chars": 19, "search_query_hash": "5f0c1d2e9a7b", "search_timed_out": false, "added_passages": 1, "check_ms": 2104.6}
    ]}
  ],
  "passages": [
    {"tier": "wiki", "namespace": "wiki", "file_path": "wiki/bike.md", "page_number": 1, "chunk_index": 0, "score": 0.64, "rank": 1, "cited": false},
    {"tier": "raw", "namespace": "raw", "file_path": "bike.md", "page_number": 1, "chunk_index": 0, "score": 0.71, "rank": 1, "cited": true},
    {"tier": "raw", "namespace": "raw", "file_path": "garage.md", "page_number": 2, "chunk_index": 3, "score": 0.52, "rank": 2, "cited": false, "round": 2}
  ],
  "timings": {"hyde_ms": null, "embed_ms": 41.0, "retrieve_ms": 12.5, "generate_ms": 2210.3, "first_token_ms": 1460.2, "total_ms": 2265.1},
  "config": {"hybrid_search": true, "hyde": false, "llm_model": "qwen3.5:9b", "embed_model": "nomic-embed-text", "retrieval_min_score": 0.5, "agentic_retrieval": true, "agentic_max_rounds": 2},
  "conversation_id": "1d2e3f40-5a6b-4c7d-8e9f-a0b1c2d3e4f5",
  "message_id": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d"
}
```

- `outcome`: `answered`, `refused` (every tier empty or refused), `greeting` (canned small-talk reply, nothing retrieved), `error` (`error` holds the exception type, never its message) or `stopped` (the client closed the stream before `done`).
- `tiers`: each routing tier retrieved, in order (`artifact` = this chat's uploads, `wiki`, `raw`), with `result` `empty`, `refused`, `answered` or `unfinished` (failed or stopped mid-answer). A refusal, a wiki answer and a raw fallback are told apart by `outcome`, `answer_tier` and `wiki_refused` alone.
- `tiers[].rounds` (#171): the agentic checks run on that tier, empty when the loop is off (and on traces written before it). Each has the `round` whose passages were judged, the `verdict` (`sufficient`, `insufficient`, `failed` for an unusable reply or a model error, `timeout` when `AGENTIC_TIME_BUDGET_SECONDS` ran out), the query searched next as `search_query_chars` (its length after cleaning) and `search_query_hash` (the first 12 hex digits of its SHA-256), both `null` if no search followed (sufficient, failed, timed out, or no new usable query), `search_timed_out` when that search was cut off by the time budget, how many new passages that search `added_passages`, and `check_ms`. The query text and the model's "what is missing" sentence are not stored (#254): the model writes both while reading the passages, so they can restate document content, and a trace holds references only. The fingerprint still shows that a search happened and whether two rounds searched the same thing. Traces stored before #254 are scrubbed to this shape by the startup prune pass. Check time is not one of the stage timings below, so with the loop on the stages add up to `total_ms` minus the rounds' `check_ms`.
- `passages`: **references, never text**: namespace, path, page, chunk index, cosine `score`, `rank` (1-based position in the tier's context: the RRF-fused rank with hybrid search on) and `cited` (its file is among the answer's citations), plus `round` (the agentic round whose search found it; 1 = the ordinary search, #171). Read the text with `GET /admin/chunks` while the file is still indexed; once it is deleted from its source, the reference stops resolving.
- `timings` (milliseconds): `hyde_ms` (`null` unless HyDE ran), `embed_ms`, `retrieve_ms` (search only, embedding excluded) and `generate_ms` (every model call, refused tiers included) add up to `total_ms` apart from a little bookkeeping time. `first_token_ms` is when the first visible token of a streamed answer went out (`null` for `POST /query`).
- `conversation_id` / `message_id`: set once the answer is saved with its `trace_id` (see Conversation Endpoints); `null` otherwise.

Traces are kept for `TRACE_RETENTION_DAYS` (default 30) and pruned at startup and every `TRACE_PRUNE_INTERVAL_MINUTES` (default 60). `TRACE_RETENTION_DAYS=0` turns tracing off (responses carry `trace_id: null`) and the next prune deletes every stored trace.

## MCP tools (not HTTP)

The opt-in MCP server (#172) is not an HTTP route: an MCP client starts
`python -m app.mcp_server` and talks to it over stdio. Its three read-only
tools mirror endpoints above: `search_documents` (passages from the hybrid
retriever, raw namespace), `ask_documents` (the `POST /query` answer path, plus
a `refused` flag) and `list_sources` (`GET /sources`). Inputs, outputs, setup
and the privacy trade-off: [mcp.md](mcp.md).

## Related
- [Architecture](architecture.md)
- [MCP server](mcp.md)
- [Ingestion Pipeline](ingestion-pipeline.md)
- [Wiki Compiler](wiki-compiler.md)
- [Development Guide](development-guide.md)
