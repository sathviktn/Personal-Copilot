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

Semantic Versioning on a **0.x** line until the whole product is finished.

- **0.x** means "pre-1.0: the API may still change between minors". Each
  milestone that lands on `main` bumps the **minor** (0.6 → 0.7 → 0.8 → …), in
  the order milestones land. Minors are not capped at 9: 0.9 is followed by 0.10.
- **Patch** (0.7.0 → 0.7.1) is for hotfixes promoted straight to `main`.
- **1.0.0** is the final product, cut once and only when the core product is
  done: answer quality (M8), the open security P1s (M3) and agentic retrieval
  with the MCP server (M9), followed by one full end-to-end round. No
  intermediate milestone is released as 1.0.0, however complete the base app
  feels (owner decision, 2026-12-04). The proactive layer (Gmail, Google Drive,
  desktop notifications) is not part of that bar: it stays experimental and off
  by default, and continues after 1.0 (owner decision, 2026-12-04: "the final
  product is about getting the core features ready; the connectors can always
  wait"). Milestone titles carry no `v1.x` labels. At 1.0 the public API and
  config are promised stable.

Why not reset to 0.0.1? SemVer's 0.x range already means "not stable yet", and
the existing tag `v0.5.0` plus five CHANGELOG sections are real history; a reset
would make the CHANGELOG lie about what shipped when.

## Release procedure

A release is a promotion: the version bump travels up with the milestone, so
nothing is committed to `main` directly and no back-merge is needed. This
costs two tested pull requests (about 15 billed Actions minutes). The earlier
procedure bumped on `main` after promoting and needed five pull requests,
each merge re-running the suites (about 57 minutes; #220).

1. **Bump on the phase branch**, as its last change, through a normal PR into
   `phase-N` (`chore: release vX.Y.Z`):
   - `backend/pyproject.toml` version, then `cd backend && uv lock`
   - `frontend/package.json` version (`npm version X.Y.Z --no-git-tag-version`
     updates `package-lock.json` too)
   - README badge, and the example `/health` response in `docs/api.md`
   - `CHANGELOG.md`: rename `## [Unreleased]` content into `## [X.Y.Z] - date`
     and add a fresh empty `## [Unreleased]` above it
   - "latest `vX.Y.Z`" in CLAUDE.md
   - run `cd backend && uv run pytest tests/test_version.py`
2. **Promote** `phase-N → develop`, then `develop → main`. Both are merge
   commits, never squash (CLAUDE.md "Git Workflow"). The full test workflows
   run on each of these two pull requests; both must be green.
3. **Tag and publish** from the merge commit on `main`:
   ```bash
   git fetch origin && git tag -a vX.Y.Z origin/main -m "vX.Y.Z"
   git push origin vX.Y.Z
   gh release create vX.Y.Z --repo sathviktn/personal-copilot --verify-tag \
     --title "vX.Y.Z" --notes-file <(awk '/^## \[X.Y.Z\]/{f=1;next} /^## \[/{f=0} f' CHANGELOG.md)
   ```

After this `main` and `develop` each hold one merge commit the branch below
them lacks. That is expected and carries no content; the next promotion
merges cleanly. Back-merge (`main → develop → phase-N`) only when something
with content lands on `main` or `develop` directly, such as a hotfix.

**Hotfix** (patch release): branch from `main`, fix, bump the patch version in
the same PR, merge into `main`, tag, then back-merge.

## Checklist (copy into the promotion PR)

- [ ] Version bumped on the phase branch: `pyproject.toml`, `uv.lock`,
      `package.json`, `package-lock.json`, README badge
- [ ] CHANGELOG section dated; `[Unreleased]` emptied
- [ ] `test_version.py` passes
- [ ] `phase-N → develop` merged with a merge commit, workflows green on the PR
- [ ] `develop → main` merged with a merge commit, workflows green on the PR
- [ ] Tag `vX.Y.Z` pushed; GitHub Release created from the CHANGELOG section
