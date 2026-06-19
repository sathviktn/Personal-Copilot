# AGENTS.md

This file provides guidance to Codex when working with code in this repository.
Read this entire file before writing any code. Follow every instruction here strictly.

***

## Who I Am (Developer Context)

- **Name:** Sat
- **Location:** Melbourne, Australia
- **Hardware:** M5 MacBook (Apple Silicon — use MLX-optimised models via Ollama)
- **Role target:** AI Engineer / Senior Software Engineer / DevOps Engineer
- **Current setup:** VS Code with Codex extension (not Codex.ai web)

***

## Project Overview

**Personal Copilot** is a local-first, Jarvis-style AI assistant that knows everything about the user.
It answers questions grounded strictly in the user's own documents (notes, PDFs, work files, learning resources).
No hallucinations. No data leaves the machine. Built to showcase AI Engineer + DevOps skills publicly on GitHub.

Inspired by two approaches combined:
1. **RAG (Retrieval-Augmented Generation)** — chunk, embed, retrieve at query time
2. **Karpathy LLM Wiki pattern** — pre-synthesise documents into a structured wiki for better cross-document reasoning

***

## Tech Stack

| Layer | Technology | Reason |
|---|---|---|
| Backend | Python 3.11, FastAPI | Industry standard for AI APIs; async; fast |
| Package manager | uv | 100x faster than pip; modern standard |
| Orchestration | LangChain v0.3+ (split packages) | RAG chains, loaders, retrievers |
| Embeddings | Nomic Embed v2 via Ollama (MLX) | Free, local, private, top MTEB quality on M5 |
| Vector DB | PostgreSQL + pgvector | One DB for everything; SQL joins; upgrade path to Qdrant |
| LLM | qwen3:14b via Ollama (local, free) | Best instruction-following + reasoning at 24GB; 128K context; $0 cost |
| Testing | Pytest + DeepEval | TDD + LLM-as-judge eval |
| Frontend | React + TypeScript + Vite | Production-grade; industry standard in AU |
| Infra | Docker Compose → Kubernetes → Terraform | Phase progression |
| CI/CD | GitHub Actions | Auto on every push; free for public repos |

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
├── AGENTS.md                        ← This file
├── README.md
├── .env                             ← Never commit (gitignored)
├── .env.example                     ← Commit this (no real values)
├── .gitignore
├── .github/
│   └── workflows/
│       ├── ci-backend.yml
│       ├── ci-frontend.yml
│       └── deploy.yml               ← Phase 4+
├── backend/
│   ├── pyproject.toml               ← uv managed
│   ├── .python-version              ← pins 3.11
│   ├── app/
│   │   ├── main.py                  ← FastAPI app entrypoint
│   │   ├── api/
│   │   │   └── routes.py            ← /ingest, /query, /health endpoints
│   │   ├── core/
│   │   │   ├── config.py            ← Pydantic Settings (loads .env)
│   │   │   └── database.py          ← SQLAlchemy + pgvector connection
│   │   ├── services/
│   │   │   ├── ingestion.py         ← Parse → chunk → embed → store
│   │   │   ├── retrieval.py         ← pgvector similarity search
│   │   │   ├── rag_chain.py         ← LangChain RAG chain (grounded prompt)
│   │   │   └── wiki_compiler.py     ← Phase 2: LLM Wiki compile mode
│   │   ├── connectors/
│   │   │   ├── base.py              ← SourceConnector abstract base class
│   │   │   └── local_folder.py      ← Local .md + PDF connector
│   │   └── models/
│   │       └── schemas.py           ← Pydantic request/response models
│   └── tests/
│       ├── conftest.py              ← Shared fixtures
│       ├── test_parser.py           ← PDF + Markdown extraction tests
│       ├── test_chunking.py         ← Chunk size + overlap tests
│       ├── test_embedding.py        ← Ollama connection + vector dim tests
│       ├── test_metadata.py         ← Metadata persistence tests
│       ├── test_retrieval.py        ← Similarity search tests
│       └── test_api.py              ← FastAPI endpoint integration tests
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   ├── tsconfig.json
│   └── src/
│       ├── App.tsx
│       ├── components/
│       │   ├── Chat.tsx
│       │   ├── MessageBubble.tsx
│       │   ├── SourceCard.tsx       ← Shows which doc the answer came from
│       │   └── FileManager.tsx      ← Phase 2+
│       └── api/
│           └── client.ts            ← API calls to FastAPI backend
├── infra/
│   ├── docker/
│   │   ├── docker-compose.yml       ← postgres + backend + frontend
│   │   └── docker-compose.dev.yml   ← local dev with hot reload
│   ├── k8s/                         ← Phase 3
│   └── terraform/                   ← Phase 4
├── docs/
│   ├── architecture.md
│   ├── setup-guide.md
│   ├── ingestion-pipeline.md
│   └── adr/
│       ├── adr-001-pgvector.md
│       ├── adr-002-nomic-embed.md
│       ├── adr-003-langchain.md
│       ├── adr-004-tdd-deepeval.md
│       └── adr-005-hybrid-rag-wiki.md
└── workspace/                       ← GITIGNORED — personal docs go here
    ├── about-me/
    ├── work/
    ├── learning/
    └── projects/
```

***

## Environment Variables

All loaded from `.env` via Pydantic Settings in `backend/app/core/config.py`.

```env
# LLM
OPENAI_API_KEY=sk-...
LLM_MODEL=gpt-4o-mini

# Database
POSTGRES_USER=copilot
POSTGRES_PASSWORD=copilot
POSTGRES_DB=copilot
DATABASE_URL=postgresql://copilot:copilot@localhost:5432/copilot

# Ingestion
DOCS_FOLDER=./workspace
CHUNK_SIZE=400
CHUNK_OVERLAP=50

# Embeddings (Ollama local)
EMBEDDING_MODEL=nomic-embed-text
OLLAMA_BASE_URL=http://localhost:11434

# App
DEMO_MODE=false
LOG_LEVEL=INFO
```

***

## Coding Standards

### Python
- Use type hints on every function signature
- Use Pydantic v2 for all data models
- Use `async def` for all FastAPI route handlers
- Maximum function length: 40 lines — split if longer
- Use `ruff` for linting (configured in pyproject.toml)
- No bare `except:` — always catch specific exceptions
- Log errors with `logging` module, not `print()`

### Comments & Documentation (project-specific override)
This project deliberately overrides Codex's default "no comments unless WHY is non-obvious" rule. Treat documentation as a deliverable — the repo is a public portfolio piece, and a senior engineer reading any file should not have to re-derive intent from the call graph.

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
    → chunk (400 tokens, 50 overlap, preserve headings)
    → embed (Nomic Embed v2, local Ollama)
    → store in pgvector with metadata (file_path, page_number, chunk_index, timestamp)
    → query: embed question → cosine similarity → top-8 chunks
    → grounded prompt → gpt-4o-mini → answer + citations
```

### Layer 2 — LLM Wiki (Phase 2, compile mode)
```
workspace/ docs
    → LLM reads raw docs
    → writes structured wiki pages (Markdown, cross-linked)
    → stored in pgvector (separate namespace: wiki)
    → query hits wiki first, falls back to raw RAG
```

### Phase 3 — Advanced RAG (hybrid search + reranking)
```
query
    → BM25 keyword search (sparse)
    → pgvector semantic search (dense)
    → merge with Reciprocal Rank Fusion (RRF)
    → cross-encoder reranking (local model)
    → top-5 reranked chunks → grounded prompt → answer
```

***

## Key Rules (Never Break These)

1. **Never answer from parametric knowledge.** The LLM prompt must always say: "Answer only from the context provided. If the answer is not in the context, say 'I don't have that information in your documents.'"
2. **Never commit the `.env` file.** Use `.env.example` for structure.
3. **Never commit the `workspace/` folder.** Personal data stays local.
4. **Always write tests first** (TDD). No exceptions.
5. **Always use the `backend/.venv` Python** — not system Python.
6. **Always run `uv run ruff check .` before committing Python code.**
7. **One file at a time.** Build, test, commit, then move to the next file.
8. **No Streamlit.** The UI is React + TypeScript only.
9. **No hardcoded values.** Everything goes through `config.py` and `.env`.
10. **Keep Phase 1 simple.** No auth, no multi-user, no cloud — that comes later.
11. **Never use pip.** Always use `uv add <package>` to add dependencies and `uv sync` to install. The `uv.lock` file must always be committed and kept up to date.
12. **Pydantic Discriminated Unions for connectors (Phase 2+).** When handling multiple source types (Local, GoogleDrive, Slack) in a single request model, use Pydantic v2 Discriminated Unions — not `Union[TypeA, TypeB]` without a discriminator.
13. **ARM64 Docker awareness.** Always add `platform: linux/arm64` in docker-compose.yml services and use `--platform=linux/arm64` in Dockerfiles where needed to ensure native M5 performance. Never let images default to amd64.

***

## Phase Roadmap

| Phase | What gets built | Key skills demonstrated |
|---|---|---|
| 1 | TDD ingestion + RAG + FastAPI + React + Docker + CI | LangChain, pgvector, TDD, FastAPI, Docker |
| 2 | LLM Wiki layer + folder watcher + local upload + Google Drive connector | Karpathy Wiki, connector architecture, automation |
| 3 | Kubernetes deployment (local kind cluster) | K8s manifests, StatefulSet, CronJob, Ingress |
| 4 | Terraform IaC + LLM observability + DeepEval golden set | Terraform, MLOps, eval pipelines |
| 5 | Voice interface (Whisper STT + ElevenLabs TTS) | Multimodal, streaming, Jarvis UX |
| 6 | Upgrades: Qdrant, BGE-M3, live demo deploy | Production-grade swap, Vercel + Railway |

***

## How to Run (Quick Reference)

```bash
# Start everything
docker compose -f infra/docker/docker-compose.yml up

# Backend only (dev mode)
cd backend && uv run uvicorn app.main:app --reload

# Run tests
cd backend && uv run pytest tests/ -v

# Lint
cd backend && uv run ruff check .

# Frontend dev
cd frontend && npm run dev
```

***

## Current Status

### Phase 1 Progress
- [x] Repo scaffold
- [x] pyproject.toml + uv venv
- [x] docker-compose.yml
- [x] GitHub Actions CI (backend + frontend)
- [x] conftest.py (lazy `require_ollama` + `require_db` fixtures)
- [x] test_parser.py
- [x] test_chunking.py
- [x] test_embedding.py
- [x] test_metadata.py
- [x] test_retrieval.py
- [x] test_api.py
- [x] core/config.py
- [x] core/database.py
- [x] models/chunk.py (ORM) + models/schemas.py (Pydantic API models)
- [x] connectors/base.py (SourceConnector protocol + typed source factory)
- [x] connectors/local_folder.py
- [x] services/ingestion.py (chunk_documents, get_embeddings, IngestService)
- [x] services/retrieval.py (RetrievalService over pgvector cosine distance with namespace filtering)
- [x] services/rag_service.py (wiki-first query orchestration with raw fallback)
- [x] services/wiki_compiler.py (manual LLM Wiki page generation + wiki namespace storage)
- [x] services/watcher.py (opt-in watcher state machine)
- [x] services/rag_chain.py (inlined into main.py for Phase 1 — strict-grounding prompt is ~12 lines)
- [x] api/routes.py (inlined into main.py for Phase 1)
- [x] main.py (FastAPI app with /health, /ingest, /wiki/*, /watcher/*, /query; lifespan runs init_db)
- [x] backend/Dockerfile
- [x] frontend/src/api/client.ts (typed fetch wrapper; `api.health/ingest/ingestStatus/wiki/watch/query`; `ApiError`)
- [x] frontend/src/components/SourceCard.tsx (basename + path + `% match` badge; button when `onClick` present)
- [x] frontend/src/components/ChatMessage.tsx (user vs assistant bubble; `react-markdown` for assistant; SourceCard grid below)
- [x] frontend/src/components/IngestPanel.tsx (folder-path input + source-type chips + submit; spinner + success/error states)
- [x] frontend/src/components/Phase2Controls.tsx (wiki compile + watcher status/actions)
- [x] frontend/src/App.tsx (two-pane shell; health polling; chat list + input; loading placeholder; auto-scroll; inline error messages)
- [x] frontend/index.html (title = "Personal Copilot")
- [x] docker-compose.yml final (Postgres + backend + frontend; host Ollama for M5/MLX performance)
- [x] All tests passing (27/27 green; full suite ~70s, dominated by qwen3:14b LLM calls)
- [x] All docs/ complete for Phase 1 (architecture, ingestion-pipeline, connectors, api, development-guide, ADRs 001–005)
- [x] Phase 1 Definition of Done met — full RAG path works end-to-end (Ollama + pgvector + FastAPI + React); 27/27 tests green; ADRs written; README quickstart documents the four-terminal local-dev flow

### Phase 1.1 UX Polish (post-ship)
- [x] Native folder picker in `IngestPanel` (`<input type="file" webkitdirectory>`) with editable absolute-path field below
- [x] Per-file progress callback in `IngestService.ingest_folder` (`Callable[[str, int, int], None]`, `"scanned"` sentinel)
- [x] `_ingest_status` module-global + `GET /ingest/status` polling endpoint
- [x] `api.ingestStatus()` + `IngestStatus` / `IngestState` types on the frontend
- [x] Progress-bar UI with state-conditional colours, Lucide icons, 1 s polling, 10-minute safety timeout
- [x] Comprehensive docstring + inline-comment pass across the 13 source files (commenting rule flipped in the Coding Standards section above)

### Phase 2 Core Progress
- [x] `phase-2` branch created from clean pushed `phase-1`
- [x] SourceConnector protocol + disabled Google Drive typed stub
- [x] `namespace` + `file_hash` chunk fields
- [x] local DB reset helper (`make reset-db`)
- [x] LLM Wiki compiler with manual `/wiki/compile`
- [x] wiki-first `/query` routing with raw fallback
- [x] opt-in watcher endpoints/status
- [x] frontend sidebar Phase 2 controls
- [x] ARM64 backend/frontend Dockerfiles + Compose using host Ollama

### Next File To Build
Phase 2 is complete when local folder upload, Google Drive ingestion, wiki compile, and watcher flows all work with deterministic tests. Do not widen Phase 2 into Slack or broader third-party connectors.
