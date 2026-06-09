# Phase 1 Release Hardening Design

## Goal

Prepare Personal Copilot Phase 1 for a safe public GitHub push while keeping the shipped behavior intact and allowing only small, test-backed cleanup where it clearly improves reliability or minimality.

## Scope

This pass is limited to Phase 1. It covers repository safety, CI, release documentation, changelog quality, and narrowly scoped code cleanup. It does not add Phase 2 behavior such as the LLM Wiki compiler, folder watcher, Google Drive connector, backend Dockerfile, or one-command Docker Compose startup.

## Approach

The work uses a review-first flow. First, inspect tracked and untracked files for public-exposure risk, stale placeholders, oversized dependencies, missing ignore rules, brittle CI, and obvious code smells. Then apply small fixes in the existing project style. Any behavior-affecting code change must follow the repo's TDD rule: write or update the failing test first, confirm failure, implement, and re-run the targeted and relevant suite.

## Release Safety

The release must not expose `.env`, `workspace/`, personal documents, absolute local paths, real API keys, or misleading hosted-demo claims. `AGENTS.md` and other public docs may mention the project owner where already intentional, but operational docs should prefer generic placeholders over local-machine details.

## CI And GitHub

Backend CI should prove the code is healthy without making the public workflow fragile. The workflow may run lint and deterministic tests by default, while tests requiring Ollama or a live local model should be gated or documented if they are impractical in GitHub-hosted runners. Frontend CI should run install, lint, typecheck, and build.

GitHub Pages should be handled as guidance unless the repo already has a dedicated static docs or demo surface. Because the app depends on local FastAPI, Ollama, and Postgres, publishing the Vite app alone could misrepresent Phase 1 as hosted. If a Pages workflow is added, it must be framed as a static portfolio/docs/demo shell rather than the live local assistant.

## Documentation

`README.md`, `CHANGELOG.md`, `.env.example`, and docs should tell one consistent Phase 1 story: local-first RAG, four-terminal quickstart, safe personal-data boundaries, test commands, CI status, and the Phase 2 deferrals. The changelog should have a clear `0.1.0` Phase 1 release section rather than leaving all shipped work under `Unreleased`.

## Testing

Run `uv run ruff check .` before finishing backend changes. Run the relevant backend tests with `backend/.venv`/`uv run`; if Ollama or Postgres-dependent tests are skipped or unavailable, report that explicitly. Run frontend lint, typecheck, and build. For documentation-only edits, verification can be limited to syntax-sensitive checks plus repo safety scans.

## Success Criteria

- Public-safety scan finds no real secrets or personal workspace files staged for commit.
- `.gitignore` protects local data and generated outputs while keeping required lockfiles tracked.
- CI workflows are realistic for a public Phase 1 repository.
- Changelog has a clear Phase 1 release entry.
- README explains local setup and GitHub Pages limitations honestly.
- Any code cleanup is small, tested, and does not change Phase 1 feature scope.
