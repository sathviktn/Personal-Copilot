## What and why

<!-- What changes, and why. One issue per pull request. -->

Closes #

## Local checks

<!-- Paste the counts and coverage, or say why a check does not apply. -->

Backend (`cd backend`):

- [ ] `uv run ruff check .`
- [ ] `uv run ruff format --check .`
- [ ] `uv run mypy app/ --ignore-missing-imports`
- [ ] `uv run pytest tests/ -v` (coverage 90% or more; say how many tests skipped)

Frontend (`cd frontend`):

- [ ] `npm run lint && npm run typecheck && npm run test && npm run build && npm run test:e2e`

Other:

- [ ] Tests written first; docs updated if behaviour or settings changed
- [ ] No env file, personal documents or real tokens in the diff

See CONTRIBUTING.md in the repository root.
