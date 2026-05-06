# 🧠 Personal Copilot

A local-first AI knowledge assistant that answers questions grounded strictly in your own documents — notes, PDFs, and more. No hallucinations, no cloud lock-in. Built with Python, FastAPI, LangChain, pgvector, and React. Self-hostable via Docker.

![Status](https://img.shields.io/badge/status-in%20development-yellow)
![License](https://img.shields.io/badge/license-MIT-blue)

## What it does

- Point it at a folder of Markdown notes, PDFs, or documents
- Ask questions in a chat UI
- Get answers sourced strictly from your own content (with citations)
- Everything runs locally — your data never leaves your machine

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI, LangChain |
| Embeddings | Nomic Embed v2 (local, free) |
| Vector Store | pgvector (Postgres) |
| Frontend | React, TypeScript |
| Infra | Docker, Kubernetes, Terraform |
| CI/CD | GitHub Actions |

## Quick Start

```bash
cp .env.example .env
# Add your OpenAI API key to .env
docker compose up
```

Then open `http://localhost:3000`

## Project Status

| Phase | Description | Status |
|---|---|---|
| 1 | Core RAG app + Docker + CI | 🔄 In progress |
| 2 | Folder watcher + Drive connector | ⏳ Planned |
| 3 | Kubernetes deployment | ⏳ Planned |
| 4 | Terraform + LLM observability | ⏳ Planned |

## Docs

- [Architecture](docs/architecture.md)
- [Setup Guide](docs/setup.md)
- [ADRs](docs/adr/)

## License

MIT