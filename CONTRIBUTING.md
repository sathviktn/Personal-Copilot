# Contributing

Personal Copilot is a solo project, but issues and small pull requests are welcome.
For anything larger than a small fix, open an issue first so we can agree on the
approach before you spend time on it.

## Get it running

Run `make setup` (it checks your machine, recommends a model size and installs
everything), then follow the [development guide](docs/development-guide.md) for
the dev servers, the Docker stack and troubleshooting.

## Before you open a pull request

Run the same checks the promotion CI runs. All of them must pass.

Backend (needs Postgres; tests that need Ollama skip when it is not running):

```bash
cd backend && uv run ruff check .
cd backend && uv run ruff format --check .
cd backend && uv run mypy app/ --ignore-missing-imports
cd backend && uv run pytest tests/ -v
```

Frontend (the last step is the Playwright browser suite; download Chromium once
with `npm run test:e2e:install`):

```bash
cd frontend && npm run lint && npm run typecheck && npm run test && npm run build && npm run test:e2e
```

`uvx pre-commit install` runs ruff and eslint on every commit, with the same
versions as CI.

## Branches, commits and tests

- **One issue per branch,** cut from the current phase branch (the newest
  `phase-N`), named `<issue-number>-short-name`, for example `29-alembic-migrations`.
  Open the pull request back into that phase branch and say `Closes #N` in it.
- **Conventional Commits,** with the issue number:
  `feat: add PDF ingestion with metadata tagging (#12)`. Prefixes: `feat`, `fix`,
  `test`, `docs`, `chore`, `refactor`.
- **Tests first.** Write a failing test, make it pass, then tidy up. Backend
  coverage must stay at 90% or more.
- **Dependencies:** `uv add` for Python (never pip) and npm for the frontend;
  commit the lock file.
- **No personal data.** Never commit an env file or anything from `workspace/`.

How branches move to a release is in [docs/releasing.md](docs/releasing.md).

## Questions

Open an [issue](https://github.com/sathviktn/personal-copilot/issues). For a
security problem, do not open an issue: see [SECURITY.md](SECURITY.md).
