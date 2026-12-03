# Releasing

> Status: Active · Since: 2026-12-03 (#37)

One number, three places that must agree, one tag per release.

## Where the version lives

| Location | Role |
|---|---|
| `backend/pyproject.toml` → `[project].version` | **Source of truth.** `app/core/config.py` reads it at import time and exposes it as `APP_VERSION` (reported by `GET /health`). |
| `frontend/package.json` → `version` | Must match. |
| `README.md` version badge | Must match. |
| `CHANGELOG.md` | Must have a `## [X.Y.Z] - YYYY-MM-DD` section for the version. |
| git tag `vX.Y.Z` on `main` | Marks the release commit. |

`backend/tests/test_version.py` fails CI if any of the first four disagree, or if
`APP_VERSION` is ever turned back into a hand-typed string.

## Versioning policy

Semantic Versioning on a **0.x** line until the base application is complete.

- **0.x** means "pre-1.0: the API may still change between minors". Each
  milestone that lands on `main` bumps the **minor** (0.5 → 0.6 → …).
- **Patch** (0.6.0 → 0.6.1) is for hotfixes promoted straight to `main`.
- **1.0.0** is cut when the base app is done: Phase 2 polish complete, security
  hardening complete, onboarding (M6) shipped, and the golden-set gate green.
  Nothing else changes at 1.0 except the promise that the public API and config
  are stable.

Why not reset to 0.0.1? SemVer's 0.x range already means "not stable yet", and
the existing tag `v0.5.0` plus five CHANGELOG sections are real history; a reset
would make the CHANGELOG lie about what shipped when.

## Release procedure

Releases happen on `main` only, after a `develop → main` promotion PR (merge
commit, never squash — see CLAUDE.md "Git Workflow").

1. **Promote.** Open and merge `develop → main` (merge commit). CI must be green.
2. **Bump** on a short-lived branch from `main`:
   - `backend/pyproject.toml` version
   - `frontend/package.json` version (`npm version X.Y.Z --no-git-tag-version`
     updates `package-lock.json` too)
   - README badge
   - `CHANGELOG.md`: rename `## [Unreleased]` content into `## [X.Y.Z] - date`
     and add a fresh empty `## [Unreleased]` above it
   - run `cd backend && uv run pytest tests/test_version.py`
3. **PR** the bump into `main` (`chore: release vX.Y.Z`), merge.
4. **Tag and publish:**
   ```bash
   git fetch origin && git tag -a vX.Y.Z origin/main -m "vX.Y.Z"
   git push origin vX.Y.Z
   gh release create vX.Y.Z --repo sathviktn/personal-copilot --verify-tag \
     --title "vX.Y.Z" --notes-file <(awk '/^## \[X.Y.Z\]/{f=1;next} /^## \[/{f=0} f' CHANGELOG.md)
   ```
5. **Back-merge** `main → develop → phase-N` so the bump is everywhere.

## Checklist (copy into the release PR)

- [ ] `develop → main` promotion merged with a merge commit
- [ ] Backend CI, Frontend CI and Security workflows green on `main`
- [ ] Version bumped in `pyproject.toml`, `package.json`, README badge
- [ ] CHANGELOG section dated; `[Unreleased]` emptied
- [ ] `test_version.py` passes
- [ ] Tag `vX.Y.Z` pushed; GitHub Release created from the CHANGELOG section
- [ ] Back-merged to `develop` and the current phase branch
