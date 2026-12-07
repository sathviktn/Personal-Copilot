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

**1.0.0 is cut (2026-12-07): the core product is complete.** It shipped once the
core was done: answer quality (M8), the open security P1s (M3), agentic
retrieval with the MCP server (M9) and the pre-1.0 hardening pass (M10),
followed by one full end-to-end round (owner decision, 2026-12-04: "the final
product is about getting the core features ready; the connectors can always
wait").

From 1.0.0 on, versions follow normal Semantic Versioning:

- **What is promised stable:** the HTTP API documented in `docs/api.md`, the
  settings documented in CLAUDE.md's "Environment Variables" block, the MCP
  tools in `docs/mcp.md`, and the database schema through its Alembic
  migrations (an upgrade never needs a wipe).
- **Major** (1.x → 2.0.0): a breaking change to any of those, such as a removed
  or renamed route, field or setting, or a changed default that changes what
  data leaves the machine.
- **Minor** (1.0 → 1.1): new features and new settings, added without breaking
  the above; a milestone that lands on `main` is normally a minor.
- **Patch** (1.0.0 → 1.0.1): fixes only, including hotfixes promoted straight to
  `main`.
- **Not covered:** the proactive layer (Gmail reminders, Google Drive, and
  desktop notifications when they come) stays **experimental** and off by
  default. Its routes and settings may still change in a minor until it drops
  the experimental label; the CHANGELOG says so when it does.

Milestone titles carry no version labels. Never re-tag or move a released
tag.

The repository is still private; going public is a separate owner decision and
does not need a version bump.

Before 1.0.0 the project used a **0.x** line, where each milestone bumped the
minor (0.5 → 0.9) and the API could change between minors. The CHANGELOG keeps
that history as it shipped.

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
