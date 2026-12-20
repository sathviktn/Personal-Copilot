# CLAUDE.md

This file provides guidance to Claude Code when working with code in this repository.
Read this entire file before writing any code. Follow every instruction here strictly.

***

## Reference hardware

- **Hardware:** M5 MacBook (Apple Silicon — use MLX-optimised models via Ollama)

***

## Project Overview

**Personal Copilot** is a local-first, Jarvis-style AI assistant that knows everything about the user.
It answers questions grounded strictly in the user's own documents (notes, PDFs, work files, learning resources).
Answers cite their sources and refuse when the documents do not hold the answer. Nothing leaves the machine
unless an integration that sends data (MCP with a cloud client, Google Drive, Gmail) is switched on.

Inspired by two approaches combined:
1. **RAG (Retrieval-Augmented Generation)** — chunk, embed, retrieve at query time
2. **Karpathy LLM Wiki pattern** — pre-synthesise documents into a structured wiki for better cross-document reasoning

Since Phase 3 / M5 there is also a **proactive layer** (ADR-009): opt-in, read-only Gmail sync →
local bill extraction → reminders in an Upcoming panel. Same local-first rules: email bodies are
never stored, nothing is sent to a cloud model, and it is off unless `GMAIL_ENABLED=true`.
Design: `docs/proactive-assistant.md`.

***

## Tech Stack

| Layer | Technology | Reason |
|---|---|---|
| Backend | Python 3.11 (`backend/.python-version`), FastAPI, async SQLAlchemy 2 + asyncpg | Industry standard for AI APIs; async; fast |
| Package manager | uv (backend), npm (frontend) | `uv.lock` / `package-lock.json` are committed |
| Orchestration | LangChain 1.x, used narrowly: `langchain-core` (Document, messages), `langchain-ollama` (ChatOllama, OllamaEmbeddings), `langchain-text-splitters`. PDF/text/docx/pptx loaders are hand-rolled in `connectors/local_folder.py` (`langchain-community` removed in #18) | Splitters + Ollama clients only; retrieval is hand-written SQL, never LangChain's `PGVector` (ADR-003) |
| Embeddings | `nomic-embed-text` (v1.5, 768-dim) via Ollama | Free, local, private; `vector(768)` column is tied to this model |
| Vector DB | PostgreSQL 16 + pgvector (`pgvector/pgvector:0.8.7-pg16`) | One DB for chunks, conversations, sources; full-text + vector in one place |
| Migrations | Alembic (`app/migrations`, `upgrade head` on startup) | Versioned, reversible schema changes without wiping data (ADR-008) |
| LLM | qwen3.5:9b via Ollama (local, free; default since #304, was qwen3:14b) | Matched or beat qwen3:14b on the 42-question golden set at ~2.5x the speed (#291); $0 cost |
| MCP | Official MCP Python SDK (`mcp` 2.3, `MCPServer`), stdio transport only | Read-only tools for Claude Desktop / Claude Code over the existing services; no network listener (#172, `docs/mcp.md`) |
| Testing | Pytest (+ pytest-asyncio, 90% coverage gate) + a small DeepEval golden set; Vitest + Testing Library on the frontend | TDD + lightweight LLM-as-judge eval |
| Frontend | React 19 + TypeScript + Vite + Tailwind 4 | Production-grade; industry standard in AU |
| Infra | Docker Compose (ARM64-aware, Ollama on host) | Single-command local stack; no K8s/Terraform (see ADR-007) |
| CI/CD | GitHub Actions (`ci-backend.yml`, `ci-frontend.yml`, `security.yml`) | Test workflows run only where they gate a promotion: PRs into `develop`/`main`, when `backend/**` or `frontend/**` changes. Security scans run on every PR (any base) + weekly. No workflow has a `push` trigger: the PR run already tests the merged tree. PRs into a phase branch are gated by the full local checks (#213, #215, #220: the repo is private until the owner makes it public and Actions minutes are metered) |

***

## Development Methodology: TDD First

**Always write tests before writing implementation code.**

Order for every new feature:
1. Write failing test in `backend/tests/`
2. Run test → confirm it fails with a clear error
3. Implement the minimum code to make it pass
4. Refactor
5. Run full test suite to confirm nothing broke

Never skip this order. If asked to "just build it quickly," still write the test first.

***

## Project Structure

```
personal-copilot/
├── CLAUDE.md                        ← This file (single source of truth for agents)
├── AGENTS.md                        ← 5-line pointer to CLAUDE.md for Codex (ADR-007) — don't duplicate content there
├── README.md
├── CHANGELOG.md                     ← Keep a Changelog; version source of truth is backend/pyproject.toml (see docs/releasing.md)
├── CONTRIBUTING.md                  ← how to run the checks, branch and commit rules; points at make setup + docs/development-guide.md (#281)
├── SECURITY.md                      ← supported version, private reporting via the Security tab, link to docs/security.md (#281)
├── Makefile                         ← setup, setup-check, lint, test, eval-retrieval(-compare), experiment, experiments-table, reset-db, mcp-server, dev-be, dev-fe, dev-postgres, compose-up, demo-media
├── .env                             ← Never commit (gitignored)
├── .env.example                     ← Commit this (no real values)
├── .github/ISSUE_TEMPLATE/           ← bug + feature issue forms; config.yml keeps blank issues and sends security reports to the Security tab (#281)
├── .github/pull_request_template.md ← what and why, Closes #, local-check list (#281)
├── .github/workflows/
│   ├── ci-backend.yml               ← ruff + mypy + pytest (pgvector service; Ollama tests skip)
│   ├── ci-frontend.yml              ← lint + typecheck + vitest + build + Playwright e2e
│   └── security.yml                 ← pip-audit (uv.lock) + npm audit (high) + gitleaks (full history), one job; every PR + weekly
│                                       (pr-review.yml is a local-only experiment and is gitignored)
├── scripts/
│   ├── dev-backend.sh               ← checks Ollama, starts Postgres, uv sync, ruff, pytest, then uvicorn
│   ├── dev-frontend.sh              ← npm install, lint, typecheck, build, then vite
│   ├── setup_local.py               ← `make setup` / `make setup-check`: prerequisite checks, env file (never overwritten), uv sync, npm ci, model pulls; stdlib, python3.9+ (#205)
│   ├── model_tiers.json             ← hardware tiers (memory → LLM_MODEL + LLM_NUM_CTX); read by setup_local.py and the docs test (#206)
│   └── demo_media.py                ← `make demo-media`: throwaway stack + real model + sample documents → docs/media/ GIFs and PNGs (#279)
├── examples/sample-documents/       ← 10 made-up personal notes (finance, health, home, travel, work) for the quick path and the clips (#279)
├── backend/
│   ├── pyproject.toml               ← uv managed; ruff/mypy/pytest config lives here
│   ├── alembic.ini                  ← Alembic CLI config (runtime builds its own; ADR-008)
│   ├── Dockerfile                   ← python:3.11-slim, ARM64
│   ├── app/
│   │   ├── main.py                  ← app factory, lifespan, CORS, router wiring
│   │   ├── mcp_server.py            ← read-only MCP server over stdio: 3 tools, exits 2 unless MCP_SERVER_ENABLED; logs to stderr (#172)
│   │   ├── api/                     ← one route module per feature area
│   │   │   ├── health.py, query.py, ingest.py, wiki.py, sources.py,
│   │   │   ├── watcher.py, google_drive.py, conversations.py,
│   │   │   ├── gmail.py             ← OAuth, status, POST sync, DELETE disconnect & delete; owns the poll-loop tasks (#72, #73, #82)
│   │   │   ├── reminders.py         ← GET list + PATCH confirm/edit/done/dismiss/snooze (#79); 404 while GMAIL_ENABLED=false (#256)
│   │   │   ├── knowledge.py         ← /knowledge/*: read-only summary, indexed files, paged passages; no token, user documents only (#183)
│   │   │   └── admin.py             ← /admin/*: stats, config, files, chunks, traces, conversations, clear, reset; 404 unless enabled, X-Admin-Token (#161, #184, #185)
│   │   ├── core/
│   │   │   ├── config.py            ← Pydantic Settings (loads .env)
│   │   │   ├── database.py          ← async SQLAlchemy + pgvector bootstrap
│   │   │   ├── jobs.py              ← shared background-task state pattern
│   │   │   ├── log_config.py        ← applies LOG_LEVEL to the root logger at startup (API lifespan + MCP main; #255)
│   │   │   ├── health_state.py      ← degraded-state registry behind /health (#32)
│   │   │   ├── path_policy.py       ← ingest folder allowlist (ALLOWED_INGEST_ROOTS, symlink-safe)
│   │   │   ├── request_guards.py    ← pure-ASGI Host (400), Origin (403) and upload-size (413) guards; order set in main.py (#98, #99, #101)
│   │   │   └── reset_db.py          ← `make reset-db` helper (drop all + re-migrate)
│   │   ├── migrations/              ← Alembic env + versions 0001_baseline … 0005_chunk_context (inside app/ so Docker ships it; ADR-008)
│   │   ├── services/
│   │   │   ├── ingestion.py         ← chunk → embed → transactional store (rows scoped by source_id)
│   │   │   ├── chunk_context.py     ← contextual retrieval: one fenced model call per document batch → situating line per raw chunk; plain on failure (#169)
│   │   │   ├── reconcile.py         ← forget files gone from a source folder + orphan wiki pages; strict listing (#175)
│   │   │   ├── wiki_paths.py        ← wiki/<raw path> page paths ↔ originals (shared, cycle-free)
│   │   │   ├── retrieval.py         ← namespace-aware pgvector cosine search
│   │   │   ├── citations.py         ← chunks → one citation per file, further files cited only when they hold a fact the answer states (bare years excluded), score margin when the answer states none, wiki → original path (#157, #234, #284)
│   │   │   ├── rag_service.py       ← wiki-first routing + refusal contract; query() and stream() share one tier walk (and one trace, #184); production_rag_service() = the one wiring for /query, its stream and MCP (#255)
│   │   │   ├── chat_model.py        ← local_chat_model(): the one entry point, calls the active provider; reasoning=False + LLM_NUM_CTX on Ollama (#155, #158, #255);
│   │   │   │                           answer_thinking(): opt-in thinking for chat answers only (LLM_THINKING or the request's `thinking`, #291);
│   │   │   │                           require_json_replies(): the capability check of the agentic check, contextual retrieval and bill extraction (#308)
│   │   │   ├── chat_provider.py     ← ADR-011 (#308): ChatModel/ChatProvider interface, capabilities, OllamaProvider (the only ChatOllama construction)
│   │   │   │                           and OpenAICompatibleProvider (plain httpx: /chat/completions, SSE stream, /models; no redirects; bodies never logged)
│   │   │   ├── model_errors.py      ← failure_message(): model failure → what the user should do; Ollama pull hint or the OpenAI-style server's refused key / missing model / not answering; shared by /query and MCP (#204, #255, #308)
│   │   │   ├── agentic_retrieval.py ← #171 loop pieces: structured sufficiency check, round/time budget, query cleaning, context merge; off by default
│   │   │   ├── prompt_fence.py      ← <context>/<document>/<conversation> fencing shared by the answer and the agentic check (#27, #171); tag_escaper() also used by chunk_context + fact_extractor (#255)
│   │   │   ├── answer_trace.py      ← in-memory TraceRecorder: exclusive stage timings, tiers, passage references, outcome (#184)
│   │   │   ├── trace_store.py       ← background TraceWriter, link to saved message, retention prune loop (#184)
│   │   │   ├── answer_stream.py     ← SSE event type + RefusalGate: a refusal is never streamed in part (#167)
│   │   │   ├── wiki_compiler.py     ← LLM Wiki compile/store
│   │   │   ├── watcher.py           ← polling watcher (mtime snapshots)
│   │   │   ├── google_drive_auth.py ← OAuth URL/exchange/refresh (disabled by default)
│   │   │   ├── gmail_auth.py        ← gmail.readonly OAuth, 0600 token file, reauth_required state, revoke (#72, #82)
│   │   │   ├── gmail_sync.py        ← bounded full sync + history partial sync + poll loop; cursor in gmail_sync_state; no-op until connected; one forced refresh per sync on 401 (#73, #141, #143)
│   │   │   ├── gmail_data.py        ← purge every Gmail-derived row in one transaction (#82)
│   │   │   ├── bill_prefilter.py    ← pure regex gate before LLM extraction (M5, #75)
│   │   │   ├── fact_extractor.py    ← qwen3 JSON-schema bill extraction + email_facts upsert (#76)
│   │   │   ├── fact_validators.py   ← pure validators → stored high/low confidence (#76)
│   │   │   ├── reminder_planner.py  ← fact → one deduped reminder; Melbourne-time remind_at (#77)
│   │   │   ├── gmail_pipeline.py    ← MessageProcessor: prefilter → extractor → save_fact + planner (#132)
│   │   │   ├── reminder_scheduler.py ← SingletonTask loop; fire_due_reminders() = M7 notification hook (#78)
│   │   │   ├── mcp_tools.py         ← KnowledgeTools: search / ask / list-sources adapter over RetrievalService, RagService, GET /sources; size caps + untrusted notice (#172)
│   │   │   ├── knowledge_index.py   ← read-only summary/files/passages SQL for /knowledge; namespace counts shared with admin_data (#183); WikiFreshness = the one staleness rule, also behind /wiki/status (#255)
│   │   │   └── admin_data.py        ← count/list/clear SQL behind the admin API (traces #184, conversations #185); data only, never schema (#161)
│   │   ├── connectors/
│   │   │   ├── base.py              ← AsyncSourceConnector Protocol + factory (Drive; local folders go through IngestService.ingest_folder)
│   │   │   ├── local_folder.py      ← .md/.txt/.pdf/.docx/.pptx loader
│   │   │   ├── google_drive.py      ← Drive BFS connector (experimental)
│   │   │   └── gmail.py             ← read-only Gmail REST connector (GmailConnector Protocol; bodies in memory only; #73)
│   │   └── models/
│   │       ├── chunk.py             ← ChunkRecord ORM (vector(768), namespace, file_hash, nullable context #169)
│   │       ├── conversation.py      ← conversation + message ORM
│   │       ├── source.py            ← durable `sources` rows (local folder / Drive) for the Sources panel
│   │       ├── gmail_sync_state.py  ← singleton sync-cursor row (#71)
│   │       ├── email_fact.py        ← one validated bill fact per message, with its evidence quote (#71)
│   │       ├── reminder.py          ← reminder state machine row; ON DELETE CASCADE from its fact (#71)
│   │       ├── answer_trace.py      ← one answer trace per question; passages as references; cascades with its conversation (#184)
│   │       ├── ownership.py         ← UserOwnedMixin: user_confirmed_at / user_edited_at stamps on email_facts + reminders (#145)
│   │       └── schemas.py           ← Pydantic request/response models
│   └── tests/                       ← 1,911 backend tests (+ 98 `-m eval`); require_db / require_ollama skip-gates;
│                                       tests/eval/ = two golden sets + one injection set. RAG: 42 cases over a 24-file
│                                       synthetic corpus (golden_set.py, golden_corpus.py, answer_keywords.py) in three
│                                       tiers: fast gate (default, no Ollama), retrieval metrics (`-m eval`, embeddings
│                                       only, seconds; retrieval_metrics.py: JSON + `retrieval_metrics diff`), answers +
│                                       thinking-off DeepEval judge (`-m eval`, ollama_judge.py). Injection: 13 hostile
│                                       documents beside the asked-for fact (injection_set.py; fast fencing check +
│                                       `-m eval` obeyed rate per mode, #252). Bill extraction: 30 synthetic emails in
│                                       fixtures/emails/ (extraction_golden_set.py, extraction_harness.py)
│                                       (docs/evaluation.md; live API numbers in its "Performance and accuracy").
│                                       Experiments (#290): answer_checks.py = the deterministic checks shared by the
│                                       slow tier and the runner; experiment.py (`make experiment`) runs one named
│                                       configuration via test_experiment_run.py (`-m eval`, skips without
│                                       EXPERIMENT_CONFIG: clean test DB, real uvicorn, /query/stream, judge held at
│                                       qwen3:14b); experiment_config.py / experiment_results.py / experiment_table.py
│                                       are pure (config → env, run → result JSON, results → generated table);
│                                       quiet_gate.py waits (≤15 min) for 1-min load < 4 before each timed mode and
│                                       records whether it got there; the table's Load column marks "not quiet" (#291)
├── frontend/
│   ├── Dockerfile                   ← node build → nginx (ARM64); served on :3000 by compose
│   ├── nginx/default.conf.template  ← SPA fallback + security headers (strict CSP, nosniff, no-referrer, frame-ancestors 'none')
│   ├── vite.config.ts               ← dev server :5175 (strictPort) + proxy list for every backend route prefix
│   └── src/
│       ├── Root.tsx                 ← the app, or the admin page while the URL fragment is #admin (lazy import; #185)
│       ├── App.tsx                  ← thin shell
│       ├── hooks/                   ← useChat, useSources (2 s while syncing, else 30 s), useGoogleDrive, useSettings, useToasts,
│       │                               useHealth (also the `features` flags: no Gmail / reminders / Drive request while off; #256),
│       │                               useReminders (60 s poll + pure groupReminders; #80),
│       │                               useGmail (status poll + connect / sync / disconnect; #82; one instance, owned by the
│       │                               shell and passed to GmailCard; hides Upcoming while Gmail is off, #159, #256),
│       │                               useArtifactPane (Artifacts pane collapsed while the chat has none; #159)
│       │                               useSidebarCollapsed (wide-screen icon rail, persisted; drawer below lg always full; #186)
│       │                               useKnowledge (Indexed files: summary, list, paged passages; no polling, the shell refreshes it; #183)
│       │                               useFirstRun (first-run guide visibility from the knowledge summary + chats; dismissal persisted like useSidebarCollapsed; #207)
│       │                               useAdmin (admin page unlock: probes /admin/stats with the typed token, held in state only; #185), useAdminQuery (one read per admin section)
│       │                               useIngestDefaults (server chunk defaults for Settings placeholders; #160)
│       ├── components/              ← ChatView (mode picker + Thinking switch, #291), ChatMessage, Sidebar (collapsible rail + row menus, #186), ActionMenu, SourcesPanel, IngestPanel,
│       │                               KnowledgeBaseControls (wiki + watcher + Indexed files entry; was Phase2Controls, #159, #183), SettingsPage, GoogleDriveModal, ToastStack,
│       │                               UpcomingPanel (due / upcoming / needs your check / later; #80, #146),
│       │                               GmailCard (Settings → Integrations; #82),
│       │                               IndexedFilesPanel (read-only "what is indexed" view, opened from Knowledge base; #183),
│       │                               FirstRunGuide (readiness → add documents → first question, in the empty chat area; never a modal; #207),
│       │                               AdminPage + AdminSections + AdminActions (owner's admin page at #admin: overview, conversations, knowledge, sources, traces, typed-confirm actions; #185),
│       │                               SafeMarkdown (the one Markdown renderer: no remote images, link hosts visible; #253),
│       │                               ArtifactPanel (right rail hosting the shared IngestPanel), HealthDot, StatusBar (bottom strip; design pass),
│       │                               ui/ (Badge + token class recipes in styles.ts; #236), …
│       ├── polling.ts               ← the one poller: sequential, deferred first tick (StrictMode), fast/30 s interval, paused while the tab is hidden, wake() (#256)
│       ├── authWindow.ts            ← the one OAuth popup flow (Gmail + Drive): blank tab first, opener cut by hand, then the URL (#256)
│       ├── text.ts                  ← shared pluralise / countOf / basename / errorMessage (#256)
│       ├── reminderDisplay.ts       ← pure helpers for UpcomingPanel (due-date format, Gmail link, edit diff)
│       ├── knowledgeDisplay.ts      ← pure helpers for IndexedFilesPanel (summary line, passage label, indexed time)
│       ├── firstRunDisplay.ts       ← pure helpers for FirstRunGuide (readiness rows + fix commands from /health, example prompts)
│       ├── adminDisplay.ts          ← pure helpers for the admin page (probe wording, action copy, raw↔wiki pairing, tier walk)
│       ├── statusDisplay.ts         ← pure helpers for StatusBar; conversationState.ts ← pure chat-state helpers shared by the shell and tests
│       ├── *.test.ts(x)             ← 580 Vitest tests (Testing Library), colocated with source
│       └── api/client.ts            ← typed fetch wrapper; api/queryStream.ts reads the SSE answer stream (#167); api/admin.ts is the only module that may name an /admin route (#185)
│   └── e2e/                         ← 20 Playwright tests in 7 specs against a fake backend (fakeBackend.ts, page.route); frontend/README.md lists them
│   └── demo/                        ← clips.demo.ts + clip.ts: the Playwright spec `make demo-media` runs against the real app (playwright.demo.config.ts; never in CI; #279)
├── infra/docker/                    ← docker-compose.yml (+ docker-compose.dev.yml: Postgres on 127.0.0.1 for host dev); Dockerfiles live in backend/ and frontend/
├── docs/
│   ├── README.md                    ← docs index: one line per document (#280)
│   ├── architecture.md, api.md, connectors.md, development-guide.md,
│   ├── ingestion-pipeline.md, wiki-compiler.md, research.md, releasing.md,
│   ├── configuration.md             ← the settings most likely to change, and how the backend reads them (#280)
│   ├── roadmap.md                   ← phases, milestones, what is planned next (#280)
│   ├── demo-media.md                ← how the README clips are recorded and what is trimmed (#279)
│   ├── media/                       ← README GIFs and stills + clips.json, written by `make demo-media` (#279)
│   ├── evaluation.md                ← RAG golden set: tiers, metrics, flag on/off comparison, recorded baseline (#168);
│   │                                   generated "Experiments" table between markers, never hand-edited (#290)
│   ├── experiments/                 ← configurations.json (named runs) + runs/<config>-<mode>.json results (#290)
│   ├── choosing-a-model.md          ← the measured chat models side by side for a reader picking one (#291)
│   ├── mcp.md                       ← MCP server: tools, privacy trade-off, Claude Desktop / Claude Code setup, turning it off (#172)
│   ├── proactive-assistant.md       ← M5 design, failure modes, extraction eval results
│   ├── demo-gmail-reminders.md      ← manual end-to-end walkthrough against a test inbox
│   ├── security.md                  ← threat model (local single-user assumptions, controls, open findings; §7 = Gmail)
│   └── adr/adr-001-pgvector.md … adr-011-bring-your-own-model.md (ADR-010 proposed, #296; ADR-011 accepted, #306)
└── workspace/                       ← GITIGNORED — personal docs go here
```

***

## Environment Variables

All loaded from `.env` via Pydantic Settings in `backend/app/core/config.py`.

`.env.example` is the canonical reference — keep it and this block in sync. Highlights:

```env
# LLM (all local — there is no OpenAI key anywhere in this project)
LLM_PROVIDER=ollama         # ollama | openai_compatible (ADR-011, #308); any other value stops startup
LLM_BASE_URL=               # chat server address; empty with ollama = OLLAMA_BASE_URL. Local hosts only
                            # (localhost, 127.0.0.1, [::1], host.docker.internal): cloud is not available yet
LLM_MODEL=qwen3.5:9b        # default since #304; qwen3:14b stays the eval judge (tests/eval/experiment_results.JUDGE_MODEL)
LLM_NUM_CTX=8192            # one context size for every qwen3 call; a per-call size reloads the model (#158)
LLM_THINKING=false          # hidden reasoning for chat answers only; the chat's Thinking switch overrides it per
                            # question (#291). ~7x slower on qwen3:14b; qwen3.5:9b does not finish with it on

# Database
DATABASE_URL=postgresql://copilot:copilot@localhost:5432/copilot
TEST_DATABASE_URL=postgresql://copilot:copilot@localhost:5432/copilot_test

# Ingestion (CHUNK_SIZE/OVERLAP are CHARACTERS, not tokens)
DOCS_FOLDER=./workspace
ALLOWED_INGEST_ROOTS=[]      # JSON list; empty = DOCS_FOLDER + $HOME. /ingest + /sources 403 outside it (symlinks resolved)
CHUNK_SIZE=400
CHUNK_OVERLAP=50
MAX_UPLOAD_FILE_MB=10
MAX_UPLOAD_FILES=1000          # files per POST /ingest/upload; more → 413 before staging (#101)
MAX_UPLOAD_TOTAL_MB=200        # whole upload request body; more → 413 before it is read (#101)
INGEST_CONCURRENCY=4
WIKI_COMPILE_CONCURRENCY=2
WIKI_AUTO_COMPILE_ENABLED=false  # off by default: auto-recompile would queue chat behind a local LLM job

# Retrieval
RETRIEVAL_MIN_SCORE=0.5
CITATION_SCORE_MARGIN=0.15   # citations only (#157): drop files scoring > margin under the best cited file;
                             # applies only when the answer states no specific fact. Otherwise a further file
                             # is cited exactly when a passage holds one (#234, #284)
HYBRID_SEARCH_ENABLED=true   # pgvector + Postgres full-text, RRF-fused
RRF_K=60
HYDE_ENABLED=false           # hypothetical-answer embedding; costs one LLM call
# Agentic retrieval (#171): the chat model checks whether the passages suffice and, if not,
# writes a new query and the tier is searched again. Never in Fast mode. Off until measured.
AGENTIC_RETRIEVAL_ENABLED=false
AGENTIC_MAX_ROUNDS=2                 # searches per question, the first included (1-5)
AGENTIC_TIME_BUDGET_SECONDS=30       # wall-clock cap on checks + searches again
AGENTIC_RETRIEVAL_MODES=["medium","high"]   # subset of medium/high; fast is refused
CONTEXTUAL_RETRIEVAL_ENABLED=false  # chat model writes a situating line per raw chunk at ingest (#169); sync sources after flipping

# Embeddings (Ollama local)
EMBEDDING_MODEL=nomic-embed-text
OLLAMA_BASE_URL=http://127.0.0.1:11434

# Google Drive (experimental; disabled until you supply OAuth creds)
GOOGLE_DRIVE_ENABLED=false
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=http://localhost:8000/google-drive/auth/callback
GOOGLE_DRIVE_TOKEN_PATH=./workspace/.google-drive-token.json   # config.py default

# Gmail (Phase 3, #72; disabled by default — every /gmail/* route 404s until enabled)
# Reuses GOOGLE_CLIENT_ID/SECRET; scope is only gmail.readonly; separate token file.
GMAIL_ENABLED=false
GMAIL_REDIRECT_URI=http://localhost:8000/gmail/auth/callback
GMAIL_TOKEN_PATH=.local/gmail-token.json
# Gmail sync (#73): first full sync window, poll cadence, messages.get throttle
# (format=full costs 60 quota units of 6,000/user/min; 90/min = 5,400).
GMAIL_INITIAL_LOOKBACK_DAYS=60
GMAIL_POLL_INTERVAL_MINUTES=15
GMAIL_MAX_GETS_PER_MINUTE=90

# Bill extraction (#76). Stored confidence is "high" only if every deterministic
# validator passes AND the model's advisory confidence is >= this floor.
# extractor_version is derived ("<LLM_MODEL>/bill-<prompt+schema hash>"), not configured.
EXTRACTOR_MIN_MODEL_CONFIDENCE=0.7

# Reminder timing (#77, decision 4): ONE global setting, no per-reminder overrides.
# remind_at = (due_date - LEAD_DAYS) at TIME_OF_DAY in TIMEZONE, via zoneinfo, stored UTC.
REMINDER_LEAD_DAYS=1
REMINDER_TIME_OF_DAY=09:00
REMINDER_TIMEZONE=Australia/Melbourne
# Reminder scheduler (#78): tick cadence for scheduled→due / snoozed→due.
# First tick runs immediately at startup (catch-up); loop runs only when GMAIL_ENABLED=true.
REMINDER_SCHEDULER_INTERVAL_SECONDS=60

# System/admin API (#161): /admin/* inspect, clear and reset routes for testing.
# Off by default (every admin route 404s). Needs a token of 24+ characters, sent
# as the X-Admin-Token header; a shorter token keeps the routes hidden.
ADMIN_API_ENABLED=false
ADMIN_API_TOKEN=

# Answer traces (#184): one row per question (tier, passage references, stage
# timings), read via /admin/traces. Kept this many days; 0 = tracing off and the
# next prune clears stored traces. Pruned at startup and on this interval.
TRACE_RETENTION_DAYS=30
TRACE_PRUNE_INTERVAL_MINUTES=60

# MCP server (#172): read-only search / ask / list-sources tools over stdio for
# Claude Desktop, Claude Code and other MCP clients (`make mcp-server`). Off by
# default: the entry point exits 2. A cloud assistant as the client receives the
# passages it asks for (docs/mcp.md). Caps: hits per search (default / most) and
# characters per passage.
MCP_SERVER_ENABLED=false
MCP_SEARCH_TOP_K=5
MCP_SEARCH_MAX_TOP_K=10
MCP_PASSAGE_MAX_CHARS=1000

# App
CORS_ORIGINS=["http://localhost:5175","http://127.0.0.1:5175","http://localhost:3000","http://127.0.0.1:3000"]   # Vite + Compose frontend (#258); also gates writes: POST/PUT/PATCH/DELETE from any other Origin → 403 (#98)
ALLOWED_HOSTS=["localhost","127.0.0.1","[::1]"]                 # Host names the API answers to, any port; others → 400 (DNS rebinding, #99)
LOG_LEVEL=INFO               # DEBUG/INFO/WARNING/ERROR/CRITICAL, any case; anything else fails at startup (#255)
```

Settings are case-insensitive and use `AliasChoices`, so repo-friendly names bind to internal field
names (`EMBEDDING_MODEL` → `embed_model`, `DATABASE_URL` → `postgres_dsn`). Two older spellings still
bind for existing env files: `EMBED_MODEL` and `POSTGRES_DSN`; use the documented names. The test suite forces
`DATABASE_URL` to `TEST_DATABASE_URL` in `tests/conftest.py` so tests never touch the dev corpus.

***

## Coding Standards

### Python
- Use type hints on every function signature
- Use Pydantic v2 for all data models
- Use `async def` for all FastAPI route handlers
- Maximum function length: 40 lines — split if longer (ratchet: `tests/test_function_length.py`; its `KNOWN_LONG` list may only shrink)
- Use `ruff` for linting (configured in pyproject.toml)
- No bare `except:` — always catch specific exceptions
- Log errors with `logging` module, not `print()`

### Comments & Documentation (project-specific override)
This project deliberately overrides Claude Code's default "no comments unless WHY is non-obvious" rule. Treat documentation as a deliverable — the repo is a public portfolio piece, and a senior engineer reading any file should not have to re-derive intent from the call graph.

- **Every module** has a top-of-file docstring (Python) or JSDoc block (TypeScript) explaining the module's role, the two or three load-bearing decisions, and any cross-file dependencies worth knowing.
- **Every public function, method, class, and Pydantic/TypeScript interface** has a docstring/JSDoc. Python uses Google-style `Args:` / `Returns:` when the signature isn't self-evident. TypeScript uses `/** … */` on interfaces, props types, and exported functions.
- **Inline comments** (`#` / `//`) on non-obvious lines: clever expressions, defensive clamps, workarounds for library quirks, ADR cross-references, and any place a reader might reasonably ask "why this way?".
- The "explain WHY not WHAT" spirit still applies — name things well, don't narrate trivial control flow, and keep comments truthful as the code evolves.

### Commits (Conventional Commits — mandatory)
- `feat:` new feature
- `fix:` bug fix
- `test:` adding or fixing tests
- `docs:` documentation only
- `chore:` setup, config, dependencies
- `refactor:` code change with no behaviour change

Example: `feat: add PDF ingestion with metadata tagging`

### Tests
- Every service function must have at least one test
- Tests must be deterministic — no random data without seeding
- Use fixtures in `conftest.py` for shared test data
- Integration tests use a real test Postgres DB (separate from dev DB)

***

## Architecture: Hybrid RAG + LLM Wiki

### Layer 1 — RAG (default, always on)
```
workspace/ docs
    → parse (PDF/Markdown)
    → chunk (400 characters, 50 overlap)
    → embed (nomic-embed-text, local Ollama)
    → store in pgvector with metadata (file_path, page_number, chunk_index, namespace, file_hash, timestamp)
    → query: embed question → cosine similarity → top-5 chunks (default; mode-dependent)
    → grounded prompt → qwen3.5:9b via Ollama → answer + citations
```

### Layer 2 — LLM Wiki (Phase 2, compile mode)
```
workspace/ docs
    → LLM reads raw docs
    → writes structured wiki pages (Markdown, cross-linked)
    → stored in pgvector (separate namespace: wiki)
    → query hits wiki first, falls back to raw RAG
```

### Phase 3 — Retrieval Quality (hybrid search)
```
query
    → Postgres full-text keyword search (sparse)
    → pgvector semantic search (dense)
    → merge with Reciprocal Rank Fusion (RRF, k=60)
    → top-5 chunks → grounded prompt → answer
```
HyDE query expansion ships behind a config flag. Cross-encoder reranking is added
only if the golden-set eval proves relevant chunks are landing below the top-5 cut.

### Phase 3 / M9 — Agentic retrieval (#171, `AGENTIC_RETRIEVAL_ENABLED`, default off)
```
tier retrieved (round 1)
    → sufficiency check: qwen3, JSON schema {sufficient, missing, search_query}, passages fenced
    → insufficient + rounds and time left → stream status "searching_again"
    → search the same tier with the rewritten query → add the new passages
    → answer from everything gathered (same prompt, refusal sentence and citation rule)
```
One budget per question (`AGENTIC_MAX_ROUNDS`, `AGENTIC_TIME_BUDGET_SECONDS`); a failed or late
check ends the loop. Medium and High only. Each check is a round on its tier in the answer trace.

### Phase 3 — Proactive layer (M5, opt-in via `GMAIL_ENABLED`)
```
Gmail (gmail.readonly)
    → GmailSyncService (full sync 60 d, then history.list every 15 min; cursor in gmail_sync_state)
    → bill_prefilter (pure regex gate; recall-first)
    → FactExtractor (chat model, qwen3.5:9b by default; JSON-schema output, email fenced as untrusted data)
    → fact_validators (evidence must be verbatim; compute stored high/low confidence)
    → email_facts → ReminderPlanner (dedupe key; remind_at 09:00 Melbourne the day before, stored UTC)
    → reminders → ReminderScheduler (60 s tick: scheduled/snoozed → due)
    → GET/PATCH /reminders → Upcoming panel
```
The body is held in memory only. Component table and diagram: `docs/architecture.md`.

***

## Key Rules (Never Break These)

1. **Never answer from parametric knowledge.** The LLM prompt must always say: "Answer only from the context provided. If the answer is not in the context, say 'I don't have that information in your documents.'"
2. **Never commit the `.env` file.** Use `.env.example` for structure.
3. **Never commit the `workspace/` folder.** Personal data stays local.
4. **Always write tests first** (TDD). No exceptions.
5. **Always use the `backend/.venv` Python** — not system Python.
6. **Always run `uv run ruff check .` and `uv run ruff format .` before committing Python code** — or install the hooks once: `uvx pre-commit install` (runs ruff + eslint on every commit, same versions as CI).
7. **One file at a time.** Build, test, commit, then move to the next file.
8. **No Streamlit.** The UI is React + TypeScript only.
9. **No hardcoded values.** Everything goes through `config.py` and `.env`.
10. **Keep Phase 1 simple.** No auth, no multi-user, no cloud — that comes later.
11. **Never use pip.** Always use `uv add <package>` to add dependencies and `uv sync` to install. The `uv.lock` file must always be committed and kept up to date.
12. **Pydantic Discriminated Unions for connectors (Phase 2+).** When handling multiple source types (Local, GoogleDrive, Slack) in a single request model, use Pydantic v2 Discriminated Unions — not `Union[TypeA, TypeB]` without a discriminator.
13. **ARM64 Docker awareness.** Always add `platform: linux/arm64` in docker-compose.yml services and use `--platform=linux/arm64` in Dockerfiles where needed to ensure native M5 performance. Never let images default to amd64.

***

## Phase Roadmap

The roadmap was collapsed from six phases to three (ADR-007). Optimize for solo
development, iteration speed, and product value — not infrastructure breadth.
ADR-009 extends Phase 3 with a second, proactive track (one new external source: Gmail, read-only).

| Phase | What gets built | Key skills demonstrated |
|---|---|---|
| 1 — Foundation | TDD ingestion + RAG + FastAPI + React + Docker Compose + CI | LangChain, pgvector, TDD, FastAPI, Docker |
| 2 — Consolidate & Complete (shipped, v0.6.0) | LLM Wiki layer + watcher with opt-in debounced wiki auto-compile + local upload + experimental Google Drive connector + conversation persistence (PostgreSQL) + doc/code consolidation + small DeepEval golden set | Karpathy Wiki pattern, pragmatic descoping, eval-driven development |
| 3 — Retrieval Quality (core shipped) | Hybrid full-text + vector search with RRF ✔; HyDE behind a flag ✔; golden set as regression gate; cross-encoder reranking only if the golden set proves it's needed | Hybrid retrieval, evaluation, evidence-driven tuning |
| 3 — Proactive assistant (M5, shipped in v0.7.0 as experimental; live Gmail verification pending #153) | Read-only Gmail sync → deterministic pre-filter → local structured extraction + validators → deduplicated reminders → scheduler → Reminders API → Upcoming panel; disconnect & delete (ADR-009) | Structured LLM output, prompt-injection defence, eval-gated extraction, privacy by design |

Cut deliberately (ADR-007): Terraform, Qdrant/BGE-M3 swap, ElevenLabs TTS
(cloud TTS contradicts local-first; any future voice must be local-only).
Kubernetes is not a phase — at most a small optional portfolio demo later.
In progress: **M12 · Measured model choices** on `phase-9`: a committed experiment runner and one generated
results table (#290), then chat models (#291) compared on the 42-question golden set, and `qwen3.5:9b` made the
default (#304). Embedding models (#292) and chunk sizes (#293) are parked.
Released: **v1.0.1 (2026-12-08): M11 · Public launch** on `phase-8`: sample documents and recorded demo clips
(#279), the README rewrite with detail moved into `docs/` (#280), and the files a public repository is expected
to have, with the internal working notes removed and the example person in fixtures made fictional (#281). No
behaviour change in the app. Making the repository public stays the owner's call.
Before that: **v1.0.0 (2026-12-07): the core product is complete.** M9 (the MCP server #172 and agentic
retrieval #171, off by default: +1 of 42 answers, median answer time 8.5 s → 17.9 s in Medium in-process;
`docs/evaluation.md`) and M10, the pre-1.0 hardening pass (#251-#260, #264), shipped together in v1.0.0.
M8 answer quality and the M3 security P1s shipped in v0.9.0. M8 built the instruments first (answer traces #184, a 42-case golden set #168), then contextual
retrieval (#169) behind a flag that stays off until a measured gain, the admin page (#185) and the citation fix
the baseline exposed (#234). Cross-encoder reranking (#170) was closed as not needed: the 42-case baseline puts
every answer chunk in the top five (`docs/evaluation.md`); reopen only if a larger corpus shows otherwise.
M6 onboarding shipped in v0.8.0 (#41).
1.0.0 was cut when the core product was done (owner decision, 2026-12-04: core product first): M8 answer
quality, the M3 security P1s (#98, #99), M9 agentic retrieval and MCP (#171, #172), the M10 hardening pass and
one full end-to-end round. Next, after 1.0: the Gmail/Google leftovers of M5 (#153, #142, #147, #131, #144, #84) and M7 desktop notifications
(#42). They stay experimental and off by default; do not start them without the owner's word.
Versioning: normal Semantic Versioning from 1.0.0 on (`docs/releasing.md`): the HTTP API and documented
settings are stable, so a breaking change to either needs a major bump; new features are minors, fixes patches.
The proactive layer (Gmail, Drive, notifications) stays experimental and is not covered by that promise.
The repository is still private; going public is a separate owner decision.

***

## How to Run (Quick Reference)

Prerequisites: Docker, `uv`, Node 26 LTS (`frontend/.nvmrc`: CI reads it; a test keeps the Dockerfile's `node:` major in sync), Ollama on the host with `nomic-embed-text` and
`qwen3.5:9b` pulled (or the smaller tier `make setup` recommends; `scripts/model_tiers.json`); the eval judge also needs `qwen3:14b`. Ollama always runs on the host, never in Compose.

```bash
# First run on a new machine: checks prerequisites, recommends a model tier,
# creates the env file if missing, installs deps, pulls models (#205, #206)
make setup                     # or: make setup-check (report only, changes nothing)

# Install (make setup does this)
cd backend && uv sync          # never pip
cd frontend && npm ci

# Services
ollama serve                                                    # or: make dev-ollama
docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml up postgres -d   # or: make dev-postgres
# (base Compose publishes no Postgres port; the dev override binds it to 127.0.0.1:5432 — #23)

# Dev servers (separate terminals; `make dev-be` / `make dev-fe` also lint + test before starting)
cd backend && uv run uvicorn app.main:app --reload   # http://localhost:8000  (or: make dev-be)
cd frontend && npm run dev                           # http://localhost:5175  (or: make dev-fe)

# Full stack in Docker (frontend on http://localhost:3000, backend :8000 — both 127.0.0.1-only)
docker compose -f infra/docker/docker-compose.yml up --build    # or: make compose-up

# Backend checks (same as CI)
cd backend && uv run ruff check .
cd backend && uv run ruff format --check .   # CI fails on unformatted code (#30); `ruff format .` to fix
cd backend && uv run mypy app/ --ignore-missing-imports
cd backend && uv run pytest tests/ -v        # ~2 min; eval excluded by default; needs Postgres; Ollama tests skip if it's down; 90% coverage gate
cd backend && uv run pytest tests/test_parser.py -v   # single file
cd backend && uv run pytest -m eval -v       # all eval tiers — RAG answers ~20–45 min, needs Ollama + Postgres (docs/evaluation.md)
make eval-retrieval-compare FLAG=HYBRID_SEARCH_ENABLED   # retrieval metrics off vs on, seconds, embeddings only
make experiment CONFIG=baseline   # one named configuration end to end, ~40 min with the judge (MODES=fast JUDGE=off: ~4 min)
make experiments-table            # rebuild the generated table in docs/evaluation.md from docs/experiments/runs/

# Frontend checks (same as CI). The last one is the Playwright browser suite: ~15 s, fake backend,
# its own port 5185; download Chromium once with `npm run test:e2e:install` (#246)
cd frontend && npm run lint && npm run typecheck && npm run test && npm run build && npm run test:e2e

# Schema: Alembic migrations in backend/app/migrations run on startup (ADR-008).
# After a model change: add a revision, review it, and keep tests/test_migrations.py green
cd backend && uv run alembic revision --autogenerate -m "describe change"
cd backend && uv run alembic check           # no model/migration drift
# Wipe the local dev DB and re-migrate from scratch (destroys data)
make reset-db
```

Tests use `TEST_DATABASE_URL` (default `postgresql://copilot:copilot@localhost:5432/copilot_test`);
the `copilot_test` database is created automatically on first run.

***

## Git Workflow

```
issue branch ──PR──▶ phase-N ──PR──▶ develop ──PR──▶ main ──tag──▶ vX.Y.Z
 (one issue)        (current phase)   (integration)   (released)
```

- **Branches:** `main` = released code only (tags `vX.Y.Z`, latest `v1.0.1`). `develop` = integration
  of finished phases. `phase-N` = the current phase. `phase-1` is a frozen snapshot.
- **Current phase branch: `phase-9`** (M12: measured model choices; cut from `develop` at `bb4b32c`, after v1.0.1).
  `phase-8` (M11: public launch; shipped as v1.0.1),
  `phase-7` (M9: agentic retrieval and MCP, plus M10: pre-1.0 hardening; shipped as v1.0.0),
  `phase-6` (M8: answer quality + M3 security P1s, shipped as v0.9.0),
  `phase-5` (M6: onboarding, shipped as v0.8.0), `phase-4` (M5.5: core polish, shipped as v0.7.0),
  `phase-3` (M5: proactive assistant) and `phase-2` (M2–M4) are finished and merged into `develop`.
- **Dependabot** version updates target `develop`, never a phase branch (#173); after merging one,
  merge `develop` down into the current phase branch (back-merge rule below).
- **One issue per branch**, cut from the current phase branch, named `<issue-number>-short-name`
  (e.g. `29-alembic-migrations`). PR it back into that phase branch.
- **Commits** follow Conventional Commits and reference the issue (e.g. `feat: add alembic baseline migration (#29)`).
- **PRs** say `Closes #N`. GitHub only honours that on `main`; `.github/workflows/close-linked-issues.yml`
  closes the issue when the PR merges into any other branch.
- **CI and the local gate (#215):** the repo is private until the owner makes it public, so Actions minutes are metered. A PR into a
  phase branch gets only the Security scan from CI. Before merging one, run the full local checks (backend:
  `ruff check`, `ruff format --check`, `mypy`, the whole `pytest` suite; frontend: lint, typecheck, test, build,
  `test:e2e`) and state the results in the PR body. The local gate must run every check the promotion run does:
  #242 and #246 both reached a promotion PR because CI ran a check that the local gate left out
  (`tests/test_ci_workflows.py` now fails if the documented frontend gate misses a Frontend CI script).
  Push once per PR, never work-in-progress. The full test workflows run on
  promotion PRs (`phase-N` → `develop` → `main`), once each: nothing re-runs after the merge (#220). Batch
  promotions to one per milestone. A release is those two PRs plus a tag: the version bump is the last change on
  the phase branch (`docs/releasing.md`).
- **Merge methods:** issue PRs → phase branch: squash is fine. **Promotion PRs (`phase-N` → `develop`,
  `develop` → `main`): always "Create a merge commit", never squash.** Squashing rewrites history, so the
  next promotion would show duplicate diffs and conflicts.
- **When to promote:** `phase-N` → `develop` at the end of each milestone (CI green); `develop` → `main`
  when cutting a release, then tag `main` and update CHANGELOG.
- **Back-merge rule:** anything that lands on `main` or `develop` directly (e.g. a hotfix) is immediately
  merged back down (`main` → `develop` → `phase-N`) so long-lived branches never drift.
- Never commit `.env`, `workspace/`, or `.claude/settings.local.json`.

***

## Current Status

**M12 — Measured model choices: in progress on `phase-9`.** #290 adds the experiment runner
(`make experiment CONFIG=<name>`), one JSON result file per configuration and mode in `docs/experiments/runs/`,
and the generated "Experiments" table in `docs/evaluation.md` (a fast test fails while it is stale), with the
baseline rows (`qwen3:14b`, `nomic-embed-text`, 400 / 50; Fast, Medium, High). #291 adds a quiet-machine
gate and a Load column, opt-in thinking (`LLM_THINKING`, a Thinking switch in the chat), and the chat-model
comparison: `qwen3.5:9b` scored 41 / 41 / 42 of 42 against `qwen3:14b`'s 40 in every mode, about 2.5× faster,
thinking on gained nothing (`docs/evaluation.md` "Chat models (#291)", `docs/choosing-a-model.md`). #304 makes
`qwen3.5:9b` the default for the 24 GB tier (owner decision); re-measured with it: injection set obeyed 0 / 0 / 2
(was 1 / 1 / 2), bill extraction recall 0.92 (was 0.88) with no false reminders, wiki-compiled 41/42 as before;
the judge stays `qwen3:14b`. Known limit, open owner decision: with `qwen3.5:9b` the Thinking switch often reasons
for minutes without an answer. The embedding and chunk-size comparisons (#292, #293) are parked (owner decision,
2026-12-20: no more long measurement runs for now). Local gate for #304: 1,817 backend tests (96.31% coverage,
0 skipped with Ollama running), 575 Vitest tests, 20 Playwright tests.

**M14 — Bring your own model: in progress on `phase-9`** ([ADR-011](docs/adr/adr-011-bring-your-own-model.md),
accepted 2026-12-20; built in three issues). Step (a), #308: `chat_provider.py` with the chat-model interface,
the Ollama adapter (unchanged call, pinned by a keyword-argument snapshot) and an OpenAI-style adapter over
plain `httpx`; `LLM_PROVIDER` / `LLM_BASE_URL`, local addresses only; `/health` `chat` object and the first-run
row. Fast run with `qwen35-9b` after the change: 41/42, same miss as the recorded row. Local gate: 1,911 backend
tests (96.41% coverage, 0 skipped), 580 Vitest tests, 20 Playwright tests. Next: #309 (in-app settings and key
storage, merged by the owner), then #310 (cloud opt-in).

**M11 — Public launch: shipped as v1.0.1 (2026-12-08).** Sample documents in
`examples/sample-documents/` and front-page clips recorded against the real app by `make demo-media` (#279);
the README rewritten as a one-minute read, with detail moved into `docs/` (`docs/README.md` is the index; #280);
`CONTRIBUTING.md`, `SECURITY.md`, issue forms and a pull request template, and the internal working notes
(takeover audit, backlog proposal, agent plans) removed from the tree, and the example person in fixtures and docs
made fictional (#281). No behaviour change in the app; dependency updates from `develop` ride along (#275-#278).
Final local gate on the release branch: 1,692 backend tests (96.33% coverage, 0 skipped with Ollama running),
571 Vitest tests, 20 Playwright tests. The repository stays private until the owner decides to make it public.

**Phase 1 — Foundation: shipped.** Full RAG path works end-to-end (Ollama + pgvector + FastAPI + React); Docker Compose single-command start; CI green. Historical detail lives in CHANGELOG.md and git history — do not duplicate it here.

**v1.0.0 (2026-12-07): the core product is complete.** M9 and M10 below shipped together in it. Final local
gate on the release branch: 1,632 backend tests (96.33% coverage), 571 Vitest tests, 20 Playwright tests. The
repository stays private until the owner decides to make it public.

**M10 — Pre-1.0 hardening: shipped (v1.0.0, 2026-12-07).** A review of the whole product
before it goes public, then one fix per finding: planted instructions in documents are obeyed far less often
(#252; partial: 1 of 9 in the live re-check, `docs/security.md` T4), answers render document Markdown without
remote images or disguised links (#253), agentic traces keep no model-written text and the time budget covers
the search again (#254, #251), backend and frontend clean-up (#255, #256: no idle requests to switched-off
features, `/health` reports `features`), pre-public hygiene of workflows, Compose and defaults (#258), source
and watcher races (#259, #260, #264), and these docs (#257). Measured live on the final code through the HTTP
API: 40/42 correct with the raw index and 41/42 with the wiki, 4.7-18.0 s median by mode
(`docs/evaluation.md`, "Performance and accuracy"). Counts in the project tree above.

**M9 — Agentic retrieval and MCP: shipped (v1.0.0, 2026-12-07).** A read-only MCP server over stdio
(#172, off by default) and an agentic "search again" loop (#171, off by default until it pays for its cost).

**M8 — Answer quality + M3 security P1s: shipped (v0.9.0, 2026-12-04).** Every answer records a trace (tier
walk, passage references, stage timings) readable through the token-gated admin page (#184, #227, #185, #230);
a 42-case golden set with a seconds-fast retrieval tier and a flag on/off compare is the regression gate
(#168, #235); a multi-document answer cites every file it used (#234); contextual retrieval ships behind a flag
that stays off (#169); reranking was closed as not needed on the measured baseline (#170). The local API refuses
cross-origin writes, foreign Host headers and oversized uploads (#98, #99, #101). Visual refresh on design
tokens with a WCAG AA contrast test in both themes (#236, #239). One end-to-end round on the Compose stack
passed. 1,368 backend tests (96.0% coverage) and 512 frontend tests green at release.

**M6 — Onboarding: shipped (v0.8.0, 2026-12-04).** `make setup` checks and prepares a new machine and
recommends a model tier (#205, #206); the Compose path works from a fresh clone with a non-root backend
(#204, #100); a first-run guide leads from an empty app to the first cited answer (#207); an Indexed files
view shows what is indexed (#183); README quickstart rewritten (#208). CI runs once per promotion and a
release is two pull requests (#213, #215, #220). Verified end to end on the Compose stack on the 24 GB
reference machine; smaller tiers and Linux hosts are not yet measured. 1,099 backend tests (95.7%
coverage) and 386 frontend tests green at release. Gmail/Drive under Compose (#142,
#147) remain open.

**M5.5 — Core polish: shipped (v0.7.0, 2026-12-04).** Answers in seconds (hidden thinking off, #155) and
streamed over SSE (#167); one citation per original file (#157); one context size for every mode (#158);
source sync forgets deleted files (#175); shell polish, collapsible sidebar and chat-row menus (#159, #186,
#188); token-gated admin API, off by default (#161). Detail lives in CHANGELOG.md.

**Phase 3 / M5 — Proactive assistant: experimental, released in v0.7.0, off by default.**
Off by default (`GMAIL_ENABLED=false`). Built and covered by automated tests with fakes plus the
real-model extraction eval, but **not yet run end to end against a live Gmail account**: the owner
deferred the live demo (2026-12-03) to #153, so Gmail ships labelled experimental, like Google Drive.
Every sub-issue of epic #40 except the stretch #84 (PDF attachments) has landed: schema (#71),
Gmail OAuth (#72), sync (#73), golden set (#74), pre-filter (#75), extractor + validators (#76),
planner (#77), scheduler (#78), pipeline (#132), Reminders API (#79), Upcoming panel (#80),
Gmail card + disconnect & delete (#82), docs + demo (#83), and the audit fixes #141 (no sync
before connect), #143 (revoked grant → reconnect), #145 (user edits survive re-extraction),
#146 (Later group). Open follow-ups: #131, #142, #144, #147, #148. Last real-model extraction run
(2026-12-03, qwen3:14b): amount/currency/due-date accuracy 1.00, false-high reminders 0,
bill recall 0.88 (misses tracked in #131). Running `docs/demo-gmail-reminders.md` against a
test inbox (#153) is what removes the experimental label; it does not block `phase-3` → `develop` → `main`.
Known gaps are listed in ADR-009 "As built".

**Phase 2 — Consolidate & Complete: shipped (v0.6.0).**

Shipped:
- LLM Wiki layer (`WikiCompiler`, `namespace="wiki"` storage, wiki-first query routing with raw fallback)
- Polling folder watcher with debounced wiki auto-compile after changes settle — opt-in via `WIKI_AUTO_COMPILE_ENABLED` (default off since #7, so chat isn't queued behind local LLM compile jobs)
- Browser folder upload ingestion with per-file progress + `/ingest/status` polling
- Google Drive OAuth + readonly BFS connector — **real, but experimental and disabled by default** (`GOOGLE_DRIVE_ENABLED=false`); not a stub
- ARM64 Docker stack; `make reset-db`
- Backend consolidation: `main.py` split into `app/api/{health,ingest,wiki,watcher,google_drive,query,conversations}.py`; one shared background-task pattern (`app/core/jobs.py`); compat shims and the dead `IngestResponse` schema deleted
- Conversation persistence in PostgreSQL (`conversations`/`messages` tables, full CRUD) — chats survive refresh
- Golden-set RAG evaluation under `tests/eval/`: a fast deterministic gate (expected source ranks first; refusal routing uncited) runs on every `pytest`/CI without Ollama (#35), and the slow DeepEval faithfulness judge runs via `pytest -m eval`
- ADR-006 (wiki layer), ADR-007 (descoping), docs/research.md; empty `infra/k8s/`/`infra/terraform/` removed; AGENTS.md reduced to a pointer at this file
- 868 backend tests green, 94.9% coverage; 207 frontend Vitest tests (ruff + mypy clean) — re-verified 2026-12-03 on `phase-3` after the takeover audit's fixes

Also shipped since:
- Frontend consolidation (`App.tsx` 1,159 → ~155 lines; feature hooks under `src/hooks/`), frontend wiring for conversation persistence (load/hydrate/create-lazily/mirror turns), and a delete-conversation UI
- **Phase 3 core**: hybrid retrieval (Postgres full-text + pgvector, RRF-fused, `HYBRID_SEARCH_ENABLED` default on, GIN index) and HyDE query expansion (`HYDE_ENABLED`, default off)
- README rewritten as a visual GitHub landing page (mermaid diagrams, citations)

Remaining (v1 polish, evidence-gated):
- Grow the golden set (both tiers share `GOLDEN_CASES`); add cross-encoder reranking only if the golden set shows relevant chunks landing below the top-5 cut
- Manual end-to-end testing pass with Ollama running (including `pytest -m eval`)
