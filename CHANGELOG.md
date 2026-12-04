# Changelog

All notable changes to Personal Copilot are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

Milestone M5, the **proactive assistant**: the app reads Gmail (read-only), finds bills with
the local model, and reminds you the day before each is due. Off by default
(`GMAIL_ENABLED=false`). Design: `docs/proactive-assistant.md`; decision record: ADR-009.
**Experimental, off by default:** covered by automated tests with fakes and the real-model
extraction eval, but not yet run end to end against a live Gmail account (#153).

### Added
- **System/admin API** (#161): `/admin/*` for testing and operations: `GET /admin/stats`, `/admin/config` (credentials masked), `/admin/files`, `/admin/chunks`; `DELETE /admin/conversations`, `/admin/index?namespace=raw|wiki|all`, `/admin/reminders`; and `POST /admin/reset`, which clears all data in one transaction without a restart. Off by default (`ADMIN_API_ENABLED`); requires an `X-Admin-Token` header of 24+ characters. Swagger at `/docs` now groups every route by tag and has an Authorize button for the admin token.
- **Gmail card + Disconnect & delete Gmail data** (#82, ADR-009): `DELETE /gmail` stops any running sync (awaiting it, so nothing commits after the purge), best-effort revokes the grant with Google, deletes the token file, and deletes the sync-state row and every Gmail fact (reminders cascade) in one transaction (`app/services/gmail_data.py`); a failed revoke still deletes local data and is reported as `revoke_error`. `GET /gmail/status` adds a live `sync.is_syncing`, and a successful OAuth callback restarts the poll loop. The Settings page gains an *Integrations* section with a Gmail card: connect, last sync, sync now, a **Reconnect Gmail** alert for `reauth_required`, and the delete action behind a confirm dialog.
- **Upcoming panel** (#80, ADR-009): a new **Upcoming** view in the sidebar (badged with *due + needs your check*) lists bill reminders in four groups — *Due* (overdue first), *Upcoming* (next 30 days), *Needs your check*, and a collapsed *Later* for confirmed reminders due beyond 30 days (#146). Each item shows payee, amount + currency, local due date, **autopay** / **overdue** badges, the evidence quote with sender, subject and received date (kept on screen when a poll fails), and an **Open in Gmail** link (new tab, `rel="noopener noreferrer"`). Actions: Done, Snooze 1 day, Dismiss; review items get Confirm and an inline Edit that sends only changed fields. `useReminders` polls `/reminders` every 60 s; rejected actions (409/422) surface as toasts.
- **Reminders API** (#79, ADR-009): `GET /reminders?state=` lists reminders ordered by `remind_at` (default: everything but `dismissed`; `state` repeatable or comma-separated), each joined with its email fact — payee, amount (decimal string), currency, autopay, confidence, evidence quote, sender, subject, received time and Gmail message/thread ids. `PATCH /reminders/{id}` takes a discriminated `action`: `confirm`, `edit` (corrects the fact and recomputes `remind_at`/dedupe key with the planner's own timing rule), `done`, `dismiss`, `snooze` (future, offset-aware `snooze_until`). Forbidden transitions are 409 with a readable detail. Frontend: `Reminder` types and `remindersApi.listReminders`/`updateReminder` in `api/client.ts`; `/reminders` added to the Vite proxy.
- **Gmail pipeline processor** (#132, ADR-009): `app/services/gmail_pipeline.py` — `GmailPipelineProcessor`, the `MessageProcessor` the Gmail sync now calls per message (`api/gmail.py::_get_sync_service`), chaining pre-filter (#75) → extractor (#76) → `save_fact` + `ReminderPlanner.plan` (#77) in one transaction. Non-candidates never reach the model; `low_priority` ones still do; extractor transport errors propagate so the sync keeps its cursor; the body is never logged or stored. Until now the sync dropped every message into `CountingProcessor`.
- **Reminder scheduler** (#78, ADR-009): `app/services/reminder_scheduler.py` — a `SingletonTask` loop that ticks every `REMINDER_SCHEDULER_INTERVAL_SECONDS` (default 60) and flips `scheduled → due` when `remind_at` has passed and `snoozed → due` when `snooze_until` has passed. The first tick runs immediately at startup, so a laptop that slept through 09:00 catches up within a second. `fire_due_reminders(session, now)` is the single transition function and the hook M7 (#42) will attach OS notifications to. The loop runs only when `GMAIL_ENABLED=true`.
- **Reminder planner** (#77, ADR-009): `app/services/reminder_planner.py` turns one stored fact into exactly one reminder. `remind_at` is `REMINDER_LEAD_DAYS` before the due date at `REMINDER_TIME_OF_DAY` in `REMINDER_TIMEZONE` (defaults: 1 day, 09:00, `Australia/Melbourne`), computed with `zoneinfo` and stored as UTC. A bill, its reminder email and its final notice share a `dedupe_key` (sha256 of normalised payee, amount, currency, due date) and collapse into one row. High-confidence facts are `scheduled` (or `due` if the moment has passed, flagged `overdue` if the due date has); low-confidence and undated facts go to `needs_review`; paid receipts produce nothing; autopay bills are labelled. Re-planning never resets a state the user set.
- **Local LLM bill extraction** (#76, ADR-009): `app/services/fact_extractor.py` asks `qwen3:14b` (temperature 0, Ollama `format=` JSON schema) for a `BillFact | NotAFact` discriminated union, with the email fenced as untrusted data (the #27 pattern). Pure validators in `app/services/fact_validators.py` (evidence is verbatim, amount present, day-first date re-parse with the AU-sender rule, due-date window, paid receipts never high) compute the *stored* `high`/`low` confidence; the model's own number is advisory (`EXTRACTOR_MIN_MODEL_CONFIDENCE`, default 0.7). `save_fact` upserts `email_facts` idempotently on `(source, source_message_id, kind)` and stamps a derived `extractor_version`. Rejections are logged with the message id only. The real-tier golden-set eval (`pytest -m eval`) now runs instead of skipping.
- **Deterministic bill pre-filter** (#75, ADR-009): `app/services/bill_prefilter.py` — a pure `prefilter(EmailMessageInput) -> PrefilterResult` gate (currency amount AND (due-date cue OR sender/subject hint)) that decides which synced emails are worth a local-LLM extraction call. Tuned for recall: `tests/eval/test_prefilter_fast.py` asserts 100 % of golden-set bill fixtures pass and reports the rejection rate on negatives. Gmail's `CATEGORY_PROMOTIONS` lowers priority without excluding. Called per message by the pipeline processor (#132).
- **Gmail sync** (#73, ADR-009): `app/connectors/gmail.py` (read-only REST connector behind a `GmailConnector` protocol) and `app/services/gmail_sync.py`. The first run is a full sync bounded to `GMAIL_INITIAL_LOOKBACK_DAYS` (default 60); later runs walk `history.list` from the stored `historyId`, and an expired cursor falls back to the bounded full sync. The app polls every `GMAIL_POLL_INTERVAL_MINUTES` (default 15) while Gmail is enabled, and `POST /gmail/sync` triggers one run now (202, or 409 if one is running). `messages.get` is throttled to `GMAIL_MAX_GETS_PER_MINUTE` and rate-limit answers back off exponentially. The cursor only advances after every new message was processed. `GET /gmail/status` gains the `sync` block.
- **Gmail OAuth, read-only** (#72, ADR-009): `app/services/gmail_auth.py` and `GET /gmail/auth/url`, `/gmail/auth/callback`, `/gmail/status`. The only scope requested is `gmail.readonly`; the token is written `0600` to `GMAIL_TOKEN_PATH` (default `.local/gmail-token.json`), separate from the Drive token, and never returned to the browser. Google expires refresh tokens weekly while the OAuth app is in Testing status, so `invalid_grant` becomes a persistent `reauth_required` state that the status endpoint reports instead of an error. Everything is off (`404`) until `GMAIL_ENABLED=true`.
- **Bill-extraction golden set** (#74): 30 hand-written, synthetic emails in 19 categories under `backend/tests/eval/fixtures/emails/` (utilities, telco, rates, strata, insurance, credit-card statement, direct debit, overdue notices, receipts, marketing, newsletters, ambiguous and US-format dates, foreign currency, HTML-only, prompt injection, duplicates) with a metrics harness. A fast tier runs on every `pytest` with a stubbed extractor; the real `qwen3:14b` tier runs under `pytest -m eval`. Pass bar: field accuracy ≥ 90 % and zero high-confidence reminders on negatives.
- `user_confirmed_at` / `user_edited_at` on `email_facts` and `reminders` (Alembic `0003_user_ownership_stamps`) and in the `GET /reminders` / `PATCH /reminders/{id}` response (#145).
- **Proactive-layer schema** (#71, ADR-009): Alembic revision `0002_proactive_tables` adds `gmail_sync_state` (singleton sync cursor), `email_facts` (one validated extraction per message × kind, with its evidence quote) and `reminders` (dedupe key, `ON DELETE CASCADE` from facts, `(state, remind_at)` index), with CHECK-constrained state/confidence columns, plus the matching ORM models.
- **M5 documentation and demo** (#83): `docs/demo-gmail-reminders.md` (a numbered manual walkthrough against a test inbox seeded with synthetic bills, including SQL to verify the delete path), a proactive-layer section with a data-flow diagram in `docs/architecture.md`, a rewritten Gmail section in `docs/connectors.md`, a README section, and the recorded extraction results (2026-12-03, `qwen3:14b`: amount/currency/due-date accuracy 1.00, zero false-high reminders, bill recall 0.88) in `docs/proactive-assistant.md`.

### Changed
- **ADR-009 is Accepted** (#83). Its privacy table now describes the shipped behaviour and an "As built" section lists where the implementation differs from the proposal. ADR-007's roadmap is extended, not reversed: Phase 3 has a retrieval-quality track and a proactive track.
- `docs/security.md` gains a section on the proactive layer: what is and is not stored, nine Gmail-specific threats with their controls, residual risks, and the tests behind each control (#83).
- Phase 3 work now branches from `phase-3`; `CLAUDE.md` reflects the new modules, settings and test counts (#83).

### Fixed
Found by the core end-to-end pass on the real app:
- **Dependabot no longer targets a retired branch.** Version updates now go to `develop` instead of a hand-bumped phase branch (nine update PRs had piled up against `phase-2`), and the guard test rejects any `phase-*` target instead of comparing the config with its own constant (#173).
- **Chat answers are about ten times faster.** `qwen3` was still writing a hidden chain of thought before every answer, because current Ollama ignores the `/no_think` prompt marker. The chat answerer, HyDE and the wiki compiler now disable thinking through the API (`ChatOllama(reasoning=False)`), as the bill extractor already did. Measured on the reference machine: a warm one-sentence answer went from 17–27 s to 1.5–5 s (#155).
- **Citations show each of your documents once, and only the relevant ones** (#157). `POST /query` now returns one source per file (best passage's score, plus a `passages` count) in retrieval order. After the first file, a file is dropped when its best score is below `RETRIEVAL_MIN_SCORE` or more than `CITATION_SCORE_MARGIN` (new, default 0.15) under the best cited score; the first file is always kept. Wiki-routed answers cite the original document the wiki page was compiled from instead of `wiki/...`; the corpus index is cited only when nothing else is. What the model reads is unchanged: this filters the citation list, not the context. The chat grid also merges per-chunk sources in conversations saved before the fix.
- **Switching Fast / Medium / High no longer reloads the model** (#158). Each mode used its own context size (4096 / 8192 / 32768 tokens), and Ollama reloads the model whenever that changes, so the first answer after a switch took 7.6–14.2 s instead of ~3 s. All modes now share one size, `LLM_NUM_CTX` (new, default 8192, sized for High's 20 chunks plus prompt, chat history and answer), and so do HyDE, wiki compile and bill extraction. Modes still differ in how many chunks they retrieve and in answer style.
- **Settings and upload feedback tell the truth** (#160). Chunk size and overlap are labelled in characters and default to the backend's `CHUNK_SIZE` / `CHUNK_OVERLAP`, read from the new `GET /ingest/defaults`; a value you never changed is no longer sent with chat uploads (old saved 800 / 150 defaults are dropped), and the page says the values apply to chat uploads only, not to Sources. Theme moved to its own Appearance section. While an answer is generated the chat shows "Searching your documents…" as an accessible status instead of "...". An upload where some files were added and some skipped now ends in the new `partial` state ("2 files added · 1 skipped") instead of `error`; only an upload where nothing was added is an error.
- **The app shell no longer shows internal jargon or dead space, and works on narrow windows** (#159): the sidebar's "Phase 2" panel is now **Knowledge base** (wiki + folder watcher; `Phase2Controls` → `KnowledgeBaseControls`); **Upcoming** is only listed when the backend has Gmail enabled; the empty **Artifacts** pane collapses to a slim toggle and comes back when an upload starts; below 1024 px the sidebar is a drawer behind a menu button and the open Artifacts pane overlays the chat, so at 800 px and 390 px there is no horizontal scroll, citation names are readable and the composer is full width (new Playwright spec `e2e/narrow-viewports.e2e.ts`).

Found by the M5 docs audit (#83) and fixed before release:
- Gmail sync no longer records an error before any account is connected: with no token file the poll loop is a no-op (no `gmail_sync_state` row, no Gmail call), `POST /gmail/sync` answers `409 Gmail is not connected`, and the Gmail card shows "Not connected" with no failure line. After Disconnect & delete the table stays empty across restarts (#141).
- A Gmail grant revoked at Google while the cached access token is still valid now shows **Reconnect Gmail**: a 401 from the Gmail API triggers one forced token refresh per sync, and `invalid_grant` on that refresh sets `reauth_required` (#143).
- User corrections survive re-extraction: a reminder you confirmed or edited is no longer overwritten or sent back to "needs your check" when Gmail re-delivers the email (full-sync fallback) or a duplicate notice arrives (#145).
- **Confirmed reminders due more than 30 days out no longer vanish from the Upcoming panel** (#146): `groupReminders` now returns a fourth group, *Later* (`scheduled` or `snoozed` with a due date beyond the 30-day horizon), and the panel shows it as a collapsed "Later (n)" section with the same Done / Snooze / Dismiss actions as *Upcoming*.

### Security
- **Email is treated as untrusted input** (#76). The body is fenced in a labelled block, delimiter look-alikes are defanged, the model's output is constrained to a JSON schema, and a fact whose evidence quote is not a verbatim substring of the email is discarded. Dates outside a −30/+365-day window and amounts that do not appear in the text drop the fact to low confidence, which waits for the user instead of scheduling a reminder.
- **Email bodies are never persisted or logged** (#73, #76, #132). Only extracted fields, headers, Gmail ids and a short evidence quote are stored; log lines and the stored sync error carry message ids, reason codes and exception types.
- **Disconnect & delete leaves no Gmail-derived data** (#82, #141): grant revoked, token file removed, facts and reminders and the sync cursor deleted in one transaction, including when the revoke call fails; nothing is written again until you reconnect, restarts included.

## [0.6.0] - 2026-12-03

### Added
- **Wiki staleness** (#52): `/wiki/status` adds `stale`, `raw_updated_at` and `wiki_updated_at` (newest chunk per namespace, so it survives restarts). The sidebar shows a recompile hint under **Compile wiki** when raw documents changed after the last compile.
- **`/health` reports degraded states** (#32): `hybrid_search` (`ok`/`degraded`/`disabled`, plus the failure reason) when the full-text leg silently falls back to vector-only, and `last_background_error` (latest ingest/sync/watcher/wiki failure since startup). `degraded` turns the sidebar health dot amber, with the reason in its tooltip.
- **Alembic migrations** (#29, ADR-008). Startup (`init_db`) now runs `alembic upgrade head` under a Postgres advisory lock instead of `create_all` + hand-written `ALTER ... IF NOT EXISTS` statements. The idempotent `0001_baseline` revision adopts existing dev databases in place — no reset, no data loss. A drift test fails CI if models and migrations diverge.

### Fixed
- **Watcher debounce coalesces bulk changes** (#36). A bulk copy/move/edit used to spawn one sleeping task and one re-ingest per file; changes now accumulate across polls and flush as one batch once the folder has been quiet for the debounce window, with one wiki auto-compile request per batch. One bad file no longer stops the rest of the batch.
- `make reset-db` run on its own did not import the ORM models, so `drop_all` silently dropped nothing. It now also drops `alembic_version` so the re-migration recreates every table.

### Changed
- **Wiki auto-compile is now opt-in** (`WIKI_AUTO_COMPILE_ENABLED`, default `false`). Recompiling after every ingest/watcher change ran one local LLM call per source file and queued chat behind it. Refresh the wiki with `POST /wiki/compile` or the sidebar button, or set the flag to restore the old behaviour. Note: with the flag off, the wiki can lag behind raw documents until you recompile (#7).

### Security
- **Threat model** in `docs/security.md`: local single-user assumptions, assets, attack surface, STRIDE-style threats with their controls, and the open findings from the M3 review filed as #98 (cross-origin state-changing requests), #99 (DNS rebinding / Host validation), #100 (non-root backend container), #101 (upload count/total caps) (#24).
- **Prompt-injection hardening.** Retrieved chunks are now fenced into labelled `<document>` blocks inside a `<context>` block marked as untrusted, delimiter look-alikes in chunk text and chat history are neutralised, and the system prompt forbids following instructions found inside documents. The refusal sentence is unchanged. New golden-set `injection` cases plant a hostile document and check the canary never appears while refusal/grounding still hold (#27).
- **Security headers for the Docker frontend.** nginx now serves the bundle with a strict Content-Security-Policy (`'self'` only, no inline/eval scripts, `connect-src` limited to the `VITE_API_URL` the bundle was built with, `frame-ancestors 'none'`), plus `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, `Permissions-Policy` and `Cross-Origin-Opener-Policy`; `server_tokens off` (#28).
- **Security scanning in CI** (`.github/workflows/security.yml`): `pip-audit` over the hashed `uv.lock` export, `npm audit --audit-level=high`, and gitleaks over the full git history, on every push/PR and weekly; any finding fails the build. Bumped vulnerable transitive Python deps it found (aiohttp, httpx2/httpcore2, idna, multidict, pillow, setuptools, urllib3) (#26).
- **Ingest folder allowlist.** `POST /ingest`, `POST /sources` and `POST /sources/{id}/sync` now refuse (403) local folders outside `ALLOWED_INGEST_ROOTS` (default: `DOCS_FOLDER` + home directory). Paths are resolved first, so `..` and symlinks can't escape an allowed root. If you ingest from outside your home folder (e.g. an external drive), add it to `ALLOWED_INGEST_ROOTS` (#25).
- Docker Compose now publishes the UI (`:3000`) and API (`:8000`) on `127.0.0.1` only, and no longer publishes Postgres at all; `make dev-postgres` uses the new `infra/docker/docker-compose.dev.yml` override to expose it on `127.0.0.1:5432` for host-run development (#23).

## [0.5.0] - 2026-07-20

### Added
- **Multi-source dashboard** — sources (local folders, Google Drive) are now durable named rows in a new `sources` table instead of one-off `/ingest` calls with no persisted identity. `POST/GET /sources`, `POST /sources/{id}/sync` (refresh), `DELETE /sources/{id}` (cascades its chunks, never touches a sibling source's data). Frontend: a new "Sources" panel (Sidebar toggle) to add/monitor/refresh/disconnect sources, with toast notifications the moment a source finishes syncing or fails — chat stays usable throughout a sync.
- `ChunkRecord.source_id` traces every chunk back to the source that produced it.

### Fixed
- A source sync where some files failed to embed was being marked "done" instead of surfacing the failure — now reports `error` with a count and reason. Found during live manual verification against real Ollama.
- The Vite dev proxy was missing `/conversations` and now `/sources` — local dev (`npm run dev`) needs every backend route path listed there to avoid CORS issues.

## [0.4.0] - 2026-07-20

### Added
- **OKF-conformant wiki pages** — the wiki compiler now emits Google's Open Knowledge Format (June 2026): YAML frontmatter (`id`, `category`, `updated`, `confidence`, `source`) stamped by code, LLM-supplied frontmatter stripped, `[[id]]` cross-links in the deterministic index page. See ADR-006's OKF section.
- **More file formats** — `.txt`, `.docx` (paragraphs + table rows), and `.pptx` (one document per slide; slide numbers become citation page numbers) join `.md` and `.pdf`. One shared `SUPPORTED_SUFFIXES` set now gates the connector, the watcher, and the browser-upload endpoint.

### Changed
- `/health` version now reports `0.4.0`.

## [0.3.0] - 2026-07-20

Phase 3 core (Retrieval Quality) plus the remaining v1 base-app polish.

### Added
- **Hybrid retrieval** (`HYBRID_SEARCH_ENABLED`, default on) — a Postgres full-text leg (OR-of-terms tsquery, `ts_rank` ordering, GIN index created idempotently) fused with the pgvector cosine leg via Reciprocal Rank Fusion (`RRF_K`, default 60). Exact identifiers now retrieve even when dense similarity is weak; the full-text leg degrades to vector-only on error.
- **HyDE query expansion** (`HYDE_ENABLED`, default off) — embed an LLM-generated hypothetical answer passage instead of the raw question; generation failures fall back silently to the plain question.
- **Delete-conversation UI** — hover trash button per sidebar row; deletes locally and (for persisted chats) on the backend, keeps a fresh placeholder when the last chat is deleted.
- **README landing page** — badges, mermaid architecture + query-flow diagrams, tech/config tables, roadmap, citations.

### Changed
- `/health` version now reports `0.3.0`.

## [0.2.0] - 2026-07-17

Consolidation release following a July 2026 architecture audit. No user-facing
behavior changed except the two new features (conversation persistence, the
watcher's wiki auto-compile going from documented-but-missing to real); the
rest is structure, documentation, and roadmap descoping.

### Added
- **Conversation persistence** — `conversations`/`messages` tables in Postgres; `POST/GET/DELETE /conversations` and `POST /conversations/{id}/messages` so chats survive a page refresh. Untitled chats auto-title from the first user message.
- **Golden-set RAG evaluation** — `tests/eval/` (`pytest -m eval`): deterministic refusal-contract cases plus DeepEval `FaithfulnessMetric` judged by the local Ollama model (no cloud judge).
- **`docs/adr/adr-006-wiki-layer.md`** and **`adr-007-descoping.md`** — decision records for the wiki layer (grounded in RAPTOR/GraphRAG) and the deliberate roadmap cuts.
- **`docs/research.md`** — 14 verified citations behind the RAG + wiki design, each with limitations/future-work notes translated into roadmap actions.

### Changed
- **Roadmap collapsed from 6 phases to 3** (ADR-007): Foundation, Consolidate & Complete (current), Retrieval Quality. Terraform, the Qdrant/BGE-M3 swap, and ElevenLabs TTS are cut permanently; Kubernetes is no longer a phase.
- **`main.py` split into `app/api/{health,ingest,wiki,watcher,google_drive,query,conversations}.py`** — the 996-line god-module is now a ~65-line app factory; each feature module owns its own endpoints and background state.
- **One shared background-task pattern** (`app/core/jobs.py`: `StatusStore` + `SingletonTask`) replaces three separately-invented ad-hoc global state machines (ingest status, wiki compile state, watcher poll loop).
- **Wiki auto-compile now real**, not just documented: watcher-detected changes and successful ingests schedule a debounced compile; `POST /wiki/compile` remains a manual override.
- **AGENTS.md reduced to a pointer at CLAUDE.md** — the two files had drifted (different LLM model, different env vars, different phase tables); one source of truth replaces both.
- **16 documentation contradictions fixed** — see the July 2026 audit: model name, chunk-size units (characters not tokens), top-k defaults, Google Drive token-path defaults and disabled-by-default status, stale test counts, phantom ADR filenames referenced in CLAUDE.md's old project tree, and more.
- **Google Drive connector documented honestly** as experimental/disabled-by-default (it was already real OAuth, not a stub — the docs were the ones out of sync).

### Removed
- **Compatibility shims kept alive only for old tests**: the `_rag_*` wrapper functions in `main.py`, the nested `try/except TypeError` retriever/answerer signature adapters in `RagService`, the `_reset_ingest_status` wrapper, and the dead `IngestResponse` "future synchronous mode" schema. Test fakes now implement the real protocol signatures instead.
- **Empty `infra/k8s/` and `infra/terraform/` scaffolding** — no code ever lived there.

## [0.1.0] - 2026-06-09

### Added
- **Native folder picker in `IngestPanel`** — replaces the freeform path text input with `<input type="file" webkitdirectory>`. The picker surfaces the chosen folder name (browsers strip absolute paths for security) and pre-fills an editable "Absolute path" field below for the user to correct to a full path before submission.
- **`GET /ingest/status` endpoint** — module-global `_ingest_status` dict (`state`, `progress`, `documents`, `documents_done`, `chunks`, `error`) updated by a `ProgressCallback` plumbed into `IngestService.ingest_folder`. Progress maps post-scan → 5%, embed pass → 5–95% linear in files-done, DB-write commit → 100%.
- **Per-file progress callback in `IngestService.ingest_folder`** — `Callable[[str, int, int], None]` with a sentinel `"scanned"` first event carrying the total file count. Trades slightly more Ollama round-trips for per-file UI granularity.
- **`api.ingestStatus()` in `frontend/src/api/client.ts`** — typed wrapper plus `IngestStatus` / `IngestState` interfaces mirroring the backend dict.
- **Progress-bar UI in `IngestPanel`** — Tailwind track + fill with state-conditional colours (green-pulse running, solid green done, red error), Lucide `Loader2` / `CheckCircle2` / `XCircle` status row, 1 s polling via `setInterval`, 10-minute safety timeout that surfaces a synthetic error rather than polling forever, one-shot `onIngestComplete` guard via ref.
- **Comprehensive docstring + inline-comment pass across 13 files** — every module, class, function, and Pydantic/TypeScript interface in [backend/app/](backend/app/) and the five frontend source files now carries documentation. CLAUDE.md's commenting rule was flipped to match (see *Changed*).

### Added (initial Phase 1)
- **`docs/adr/adr-001-pgvector.md`** — decision record for using pgvector on Postgres 16 over Pinecone/Weaviate/Qdrant/ChromaDB/FAISS. Context: one user, 10³–10⁵ chunks, local-first; one container beats many.
- **`docs/adr/adr-002-asyncpg-nullpool.md`** — decision record for the three coupled choices (asyncpg driver, `poolclass=NullPool`, session-scoped pytest event loop) that solved the `cannot perform operation: another operation is in progress` errors across pytest's loop and TestClient's anyio portal.
- **`docs/adr/adr-003-langchain-scoped.md`** — decision record for using LangChain only for document loaders / chunker / LLM clients, not its `PGVector` wrapper. Protects the typed `ChunkRecord` schema and lets per-file deletes stay a simple `WHERE file_path = ANY(...)`.
- **`docs/adr/adr-004-ollama-local.md`** — decision record for routing both embeddings (`nomic-embed-text`) and generation (`qwen3:14b`) through a local Ollama daemon. Ties the "no data leaves the machine" rule to the actual model surfaces.
- **`docs/adr/adr-005-tdd-sequence.md`** — decision record for the full red-first TDD sweep (27 tests red before File 8). Documents why this discipline is right for a portfolio-scoped Phase 1 and where it would over-constrain.
- **`frontend/src/App.tsx`** — Phase 1 chat shell. Two-pane layout: sidebar (sparkle logo + `IngestPanel` + health dot polled every 30 s with `Ollama ✓ DB ✓` tooltip) and main pane (scrollable message list + pinned input bar). `Message` state uses `crypto.randomUUID()`; Enter sends, Shift+Enter newlines; loading state renders a `"..."` assistant placeholder; auto-scrolls on `messages.length` or `loading` change; `ApiError`s appear inline in chat (no toasts); empty state shows centred `MessageSquareText` icon and prompt.
- **`frontend/index.html`** — `<title>` set to "Personal Copilot" (was "frontend"). Viewport meta + `StrictMode` already correct.
- **`frontend/src/components/SourceCard.tsx`** — citation card showing basename + relative path + `{score*100}% match` badge. Renders as a `<button>` when `onClick` is provided (cursor-pointer + hover), otherwise as a static `<div>`. Tailwind styling.
- **`frontend/src/components/ChatMessage.tsx`** — chat bubble. User: right-aligned dark bubble with `whitespace-pre-wrap`. Assistant: left-aligned bubble with Lucide `Bot` avatar; `react-markdown` renders the answer; `sources` array renders as a responsive grid of `SourceCard`s below.
- **`frontend/src/components/IngestPanel.tsx`** — form with folder-path input + source-type chip selector (drive/slack disabled with "coming soon" tooltip) + submit button. Calls `api.ingest()`; states are `idle | loading | success | error`; Lucide `Loader2` spinner during the request; "Ingestion started" confirmation on success; surfaces `ApiError` detail on failure. Fires `onIngestComplete` after success.
- **Tailwind v4** wired via `@tailwindcss/vite` plugin in `vite.config.ts` and `@import "tailwindcss";` at the top of `src/index.css`. Added `react-markdown` and `lucide-react` to `package.json`. `npm run typecheck` and `npm run lint` both pass.
- **`frontend/src/api/client.ts`** — typed fetch wrapper around the FastAPI backend. Exports `api.health()`, `api.ingest()`, `api.ingestStatus()`, `api.query()`, request/response interfaces matching `app/models/schemas.py`, and an `ApiError` class that surfaces FastAPI's `detail` field. Base URL from `VITE_API_URL`, default `http://localhost:8000`. `npm run typecheck` clean.
- **`backend/tests/test_parser.py`** — 4 tests for Markdown / PDF document loading, hidden-folder skipping, and source metadata preservation. Includes a hand-rolled minimal-PDF builder so the suite needs no PDF-writing dependency.
- **`backend/tests/test_chunking.py`** — 4 tests for `RecursiveCharacterTextSplitter`-based chunking: max-size, overlap, heading preservation, empty-doc handling.
- **`backend/tests/test_embedding.py`** — 4 Ollama-gated tests for embedding generation (connectivity, vector shape, 768-dim check, semantic similarity).
- **`backend/tests/test_metadata.py`** — 5 tests verifying each chunk carries `file_path`, `page_number`, `indexed_at`, `chunk_index`, `source_type`.
- **`backend/tests/test_retrieval.py`** — 5 Ollama + Postgres-gated tests for pgvector cosine retrieval (top-k, similarity threshold, grounded vocabulary, irrelevant-query handling).
- **`backend/tests/test_api.py`** — 5 tests for the FastAPI surface: `/health`, `/ingest`, and three `/query` grounded-answer scenarios.
- **`backend/app/core/config.py`** — Pydantic `Settings` singleton exposing `chunk_size`, `chunk_overlap`, `ollama_base_url`, `embed_model`, `llm_model`, `postgres_dsn`. Reads from `.env` if present.
- **`backend/app/connectors/local_folder.py`** — `LocalFolderConnector` that recursively walks a vault, loads `.md` via TextLoader and `.pdf` via PyPDFLoader, skips folders whose name starts with `.`, and sets `Document.metadata["source"]` to the path relative to the vault root.
- **`backend/app/services/ingestion.py`** — `chunk_documents()` (RecursiveCharacterTextSplitter + metadata enrichment with `file_path`, `page_number`, `chunk_index`, `indexed_at`, `source_type`) and `get_embeddings()` (OllamaEmbeddings factory wired to settings). Full `IngestService` deferred until `core/database.py` lands.
- **`docs/development-guide.md`** — env-vars table and `uv` run commands.
- **`docs/connectors.md`** — `SourceConnector` interface notes and `LocalFolderConnector` behaviour.
- **`docs/ingestion-pipeline.md`** — Mermaid flow diagram and field-level documentation for the chunking + embedding stages.
- **`backend/app/core/database.py`** — Async SQLAlchemy engine over `settings.postgres_dsn` (rewritten to `postgresql+asyncpg://` driver form), `AsyncSessionLocal` factory, `Base = DeclarativeBase`, `get_db()` FastAPI dependency, `init_db()` that runs `CREATE EXTENSION IF NOT EXISTS vector` and creates all tables.
- **`backend/app/models/chunk.py`** + **`backend/app/models/__init__.py`** — `ChunkRecord` ORM model with `id (UUID pk)`, `file_path`, `page_number`, `chunk_index`, `source_type`, `indexed_at`, `content`, `embedding (Vector(768))`. btree index on `file_path` for fast per-file deletes.
- **`backend/app/services/ingestion.py`** — `IngestService.ingest_folder(folder_path, source_type)` (async): walks vault via `LocalFolderConnector`, chunks + embeds, then atomically deletes existing rows for each touched `file_path` and re-inserts the new chunks. Idempotent re-ingestion verified end-to-end against pgvector.
- **`backend/app/services/retrieval.py`** — `RetrievalService.retrieve(question, top_k)` (async): embeds query via `get_embeddings()`, runs `ORDER BY embedding <=> :q LIMIT k` against `chunks` via SQLAlchemy + `pgvector.sqlalchemy.Vector.cosine_distance`, returns LangChain Documents with `metadata["score"] = 1 - distance` plus `file_path`, `chunk_index`, `page_number`, `source_type`.
- **`backend/app/models/schemas.py`** — Pydantic request/response models: `IngestRequest`, `IngestResponse`, `QueryRequest`, `QuerySource`, `QueryResponse`, `HealthResponse`.
- **`backend/app/main.py`** — FastAPI app with lifespan calling `init_db()`. Endpoints: `GET /health` (returns `HealthResponse` with live Ollama + DB probes), `POST /ingest` (queues `IngestService.ingest_folder` via `BackgroundTasks`, returns `{"status": "started"}`), `POST /query` (retrieves top-k chunks, calls `ChatOllama(model=settings.llm_model)` with the strict-grounding system prompt, returns `QueryResponse` with answer + sources). Off-topic queries trigger the exact refusal sentence.
- **`docs/api.md`** — endpoint reference with curl examples and request/response shapes.
- **`Makefile`** — `lint`, `test`, `dev-postgres`, `dev-ollama` targets so the mandated `ruff check` is one command.
- **`backend/pyproject.toml`** — added `ruff` (dev), `asyncpg` (runtime — async Postgres driver), `greenlet` (runtime — required by SQLAlchemy async on Python 3.11).

### Changed
- **`backend/tests/conftest.py`** — replaced the import-time `skip_if_no_ollama` mark with lazy session-scoped fixtures `require_ollama` and `require_db`. Probes run on first test use, not at conftest import, so a transient probe miss no longer permanently skips the suite.
- **`backend/pyproject.toml`** — added `pythonpath = ["."]` under `[tool.pytest.ini_options]` so `from app.x import y` resolves with the test runner.
- Test files (`test_embedding.py`, `test_retrieval.py`, `test_api.py`) now consume `require_ollama` / `require_db` as fixture parameters instead of decorators.
- **`backend/app/core/config.py`** — fields now use `AliasChoices` so `EMBEDDING_MODEL`, `DATABASE_URL`, `CHUNK_SIZE`, etc. from the repo-root `.env` bind to `embed_model`, `postgres_dsn`, `chunk_size` without renaming `.env`. `env_file` is a tuple (`"../.env", ".env"`) so the same config works whether the runner is launched from `backend/` or repo root. Verified loading the repo-root `.env` end-to-end.
- **`backend/tests/test_retrieval.py`** — `seeded_retrieval` is now a `pytest_asyncio.fixture` since `IngestService.ingest_folder` is `async`. All 5 test functions converted to `async def` + `await`.
- **`backend/tests/test_api.py`** — added session-scoped `seeded_db` fixture so the grounded-answer test has chunks to cite; `/query` tests now depend on `(require_ollama, seeded_db, client)`.
- **`backend/pyproject.toml`** — `asyncio_default_fixture_loop_scope = "session"` and `asyncio_default_test_loop_scope = "session"` so async fixtures and tests share one event loop.
- **`backend/app/core/database.py`** — engine now uses `poolclass=NullPool`. Reason: SQLAlchemy's pooled asyncpg connections become unusable when the engine is touched from FastAPI TestClient's anyio portal as well as from pytest's own event loop. Each session opens its own connection and closes it on exit; sufficient for Phase 1 traffic.
