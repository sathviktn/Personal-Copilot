# Personal Copilot — frontend

React 19 + TypeScript + Vite + Tailwind 4 UI for Personal Copilot. Repo-wide
setup, architecture, and conventions live in the root [`CLAUDE.md`](../CLAUDE.md)
and [`docs/development-guide.md`](../docs/development-guide.md).

## Commands

| Command | What it does |
|---|---|
| `npm ci` | Install exact dependencies from `package-lock.json` (Node version in `.nvmrc`) |
| `npm run dev` | Vite dev server on http://localhost:5175, proxying API routes to the backend on :8000 |
| `npm run lint` | ESLint over `src/`, `e2e/`, and `playwright.config.ts` |
| `npm run typecheck` | `tsc --noEmit` against `tsconfig.app.json` (src) and `tsconfig.node.json` (configs + e2e) |
| `npm run test` | Vitest unit/component tests (jsdom) with a v8 coverage table |
| `npm run build` | `npm run typecheck`, then build the production bundle to `dist/` |
| `npm run test:e2e:install` | One-time: download Playwright's Chromium |
| `npm run test:e2e` | Playwright browser smoke test (see below) |

## Tests

- **Unit/component (Vitest + Testing Library):** colocated as
  `src/**/*.test.ts(x)`. They stub `api.*` with `vi.spyOn`, so no backend
  is needed.
- **E2E smoke (Playwright, Chromium only):** `e2e/ingest-ask-cite.e2e.ts`
  drives the real app in a browser: upload a file through the composer's
  ingest menu, wait for ingest to finish, ask a question, and check that the
  answer and its `% match` citation card render. The query body must also
  be scoped to the uploaded file (`artifact_files`).

  The backend is stubbed at the HTTP boundary by `e2e/fakeBackend.ts`, which
  uses `page.route`. So the test needs **no FastAPI, Postgres, or Ollama**,
  it is deterministic, and it runs in about 10 s. This was a deliberate
  choice: stubbing only the LLM and embeddings would need a test hook in the
  backend and a live database. Retrieval quality and the refusal contract are
  already covered by the backend pytest suite and the golden-set eval
  (`pytest -m eval`). The fake also records any backend call it has no
  handler for, and the test fails if there are any.

  Playwright starts its own Vite server on port **5185**, so it doesn't
  collide with `npm run dev` on 5175. Set `E2E_PORT` to change it. Locally,
  Playwright reuses a server that is already running on that port. CI runs
  the browser tests only on promotion pull requests (into `develop` or
  `main`), so run them locally before merging any frontend change: they are
  the last step of the local gate in `docs/development-guide.md` (#246).

  ```bash
  npm run test:e2e:install   # once
  npm run test:e2e
  npx playwright test --ui   # interactive debugging
  npx playwright show-trace test-results/<test>/trace.zip   # after a failure
  ```
