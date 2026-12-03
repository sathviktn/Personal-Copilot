# Security & Threat Model

Personal Copilot indexes the most private data a person has — notes, work
files, PDFs, chat history — so its security model is mostly about **keeping
that data on the machine and out of reach of anything else running near it**.
This document states the assumptions, maps the attack surface, records the
controls that exist today, and lists open findings (each tracked as a GitHub
issue in milestone *M3 · Security hardening*).

Reviewed: 2026-12-03 (issue #24), against `phase-2` after the M3 hardening
PRs (#23, #25, #26, #27, #28).

---

## 1. Assumptions (what "local single-user" means)

| # | Assumption | Consequence if it stops being true |
|---|---|---|
| A1 | **One trusted human** uses the app, on their own computer. | There is no auth, no per-user data separation. Multi-user use needs an auth layer first. |
| A2 | Every service listens on **loopback only** (`127.0.0.1`): API `:8000`, UI `:3000`/`:5175`, Ollama `:11434`. Postgres is not published at all by the default Compose stack (#23). | Anything on the LAN could read every document and chat. Never put the API behind a public tunnel/reverse proxy. |
| A3 | Other **local processes run as the same OS user** and are therefore already trusted (they can read `workspace/` directly). | We don't defend against local malware; the OS account is the boundary. |
| A4 | The **browser is not trusted** to stay on our origin: the user visits arbitrary websites while the app runs. | Cross-site requests and DNS rebinding are in scope (see S1, S2). |
| A5 | **Documents are not trusted**: a PDF, email or web clipping can contain hostile text. | Prompt injection is in scope (#27). |
| A6 | **Models are local** (Ollama). Nothing is sent to a cloud LLM; the only outbound network calls are Google OAuth/Drive (opt-in, disabled by default) and package/image downloads at build time. | A cloud model or telemetry would be a data-exfiltration channel — ruled out by ADR-007 and the test-suite telemetry opt-out. |
| A7 | **Disk encryption** (FileVault) protects data at rest. The app does not encrypt the Postgres volume, chat history or the Drive token itself. | A stolen unencrypted disk exposes everything. |

## 2. Assets

| Asset | Where it lives |
|---|---|
| Personal documents | `workspace/` (gitignored) or any folder under `ALLOWED_INGEST_ROOTS` |
| Chunks + embeddings, wiki pages | Postgres (`chunks` table, `raw`/`wiki` namespaces) |
| Chat history | Postgres (`conversations`, `messages`) |
| Google Drive OAuth token (refresh token, `drive.readonly`) | `workspace/.google-drive-token.json`, file mode `0600` |
| Secrets/config | `.env` (gitignored; never read by agents — local hook) |
| The host machine's CPU/GPU | Ollama; long LLM jobs can make the machine unusable |

## 3. Attack surface & trust boundaries

```
 Other websites in the user's browser ──(A4)──┐
                                              ▼
 Browser ── UI (nginx :3000 / Vite :5175) ── API (FastAPI :8000, no auth)
                                              │      │
              Documents (A5) ── ingest ───────┘      ├── Postgres (Compose network only)
                                                     ├── Ollama (host :11434)
                                                     └── Google OAuth/Drive (HTTPS, opt-in)
```

| Surface | Entry points |
|---|---|
| HTTP API | `/ingest`, `/ingest/upload`, `/sources*`, `/query`, `/conversations*`, `/wiki/*`, `/watcher/*`, `/google-drive/*`, `/health` — see [api.md](api.md) |
| Filesystem reads | Local folder connector (`/ingest`, `/sources`), watcher |
| Untrusted content | Every ingested file → chunk text → LLM prompt; LLM-compiled wiki pages |
| OAuth | Drive auth URL + callback (state cookie) |
| Frontend | Static bundle served by nginx; Markdown rendering of model output |
| Supply chain | `uv.lock`, `package-lock.json`, Docker base images, GitHub Actions |

## 4. Threats (STRIDE-style) and controls

| ID | Threat | Control(s) in place | Status |
|---|---|---|---|
| T1 | LAN device reads documents/chats or logs into Postgres with `copilot/copilot` | Compose publishes UI/API on `127.0.0.1` only; Postgres unpublished (dev override binds it to loopback) — #23; guarded by `tests/test_compose_exposure.py` | ✅ mitigated |
| T2 | Client makes the backend read arbitrary host folders (`~/.ssh`, `/etc`) | `ALLOWED_INGEST_ROOTS` allowlist, resolved after `..`/symlinks, 403 on `/ingest`, `/sources`, `/sources/{id}/sync`; connector skips files that symlink out of the vault — #25 | ✅ mitigated |
| T3 | Upload path traversal writes outside the temp dir | `_safe_relative_path` rejects absolute, drive-letter and `..` paths | ✅ mitigated |
| T4 | Hostile document hijacks the answer ("ignore previous instructions…") | Chunks fenced in `<document>` blocks inside an untrusted `<context>`, delimiter look-alikes neutralised, system prompt forbids following document instructions, refusal contract unchanged; golden-set `injection` cases — #27 | ✅ mitigated (defence in depth; no prompt-level defence is absolute) |
| T5 | Injected instructions persist via the LLM-compiled wiki | Wiki chunks go through the same fenced answer prompt as raw chunks | ⚠️ partial — a compiled wiki page can still *paraphrase* hostile text; recompile after removing a bad source |
| T6 | XSS via model output or document text rendered in the UI | `react-markdown` without raw HTML (no `rehype-raw`), React escaping; strict CSP (`script-src 'self'`, no inline/eval) as a backstop — #28 | ✅ mitigated |
| T7 | Clickjacking / MIME sniffing / referrer leaks | `frame-ancestors 'none'` + `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer` — #28 | ✅ mitigated (Docker/nginx build; the Vite dev server sets none of these) |
| T8 | Vulnerable dependency or leaked secret lands in the repo | `security.yml`: pip-audit (hashed `uv.lock`), `npm audit --audit-level=high`, gitleaks over full history on every push/PR + weekly; Dependabot — #26, #21 | ✅ mitigated |
| T9 | Drive token theft | Token never returned to the browser; written `0600`; scope `drive.readonly`; feature disabled by default; OAuth `state` checked against an HttpOnly cookie | ✅ mitigated (relies on A3/A7 at rest) |
| **S1** | **Any website the user visits sends cross-site "simple" requests**: multipart `POST /ingest/upload` plants documents (corpus poisoning → T4), body-less POSTs start LLM jobs. CORS stops *reading* responses, not *sending* requests. | none (JSON routes are only incidentally safe: FastAPI rejects `text/plain` bodies) | ❌ open — [#98](https://github.com/sathviktn/personal-copilot/issues/98) (P1) |
| **S2** | **DNS rebinding** lets a website *read* `/conversations` and `/query` results through `127.0.0.1` | none — any `Host` header is accepted | ❌ open — [#99](https://github.com/sathviktn/personal-copilot/issues/99) (P1) |
| **S3** | Parser RCE (pypdf, python-docx/pptx, Pillow) runs as **root** in the backend container with `workspace/` mounted read-write | none — no `USER` in `backend/Dockerfile` | ❌ open — [#100](https://github.com/sathviktn/personal-copilot/issues/100) (P2) |
| **S4** | One upload request fills the disk (per-file cap only, no count/total cap) | `MAX_UPLOAD_FILE_MB` per file | ❌ open — [#101](https://github.com/sathviktn/personal-copilot/issues/101) (P3) |
| T10 | Local DoS: long LLM jobs (wiki compile, HyDE, high mode) starve the machine | Wiki auto-compile off by default (#7); single-job guards (409) on ingest/wiki/source sync | ⚠️ accepted for single-user; S1 removes the remote trigger |
| T11 | Error details (exception text, paths) returned to the client | — | ⚠️ accepted: the only client is the user; S1/S2 remove third-party readers |
| T12 | Other local processes reach Ollama/API/Postgres on loopback | — | ⚠️ accepted by A3 |

## 5. Operating guidance

- Keep services on loopback. Don't expose `:8000`/`:3000` via `ngrok`, Tailscale Funnel, a router port-forward or `--host 0.0.0.0` on a shared network.
- Narrow `ALLOWED_INGEST_ROOTS` to the folders you actually index (the default allows all of `$HOME`).
- Treat ingested third-party content (emails, downloads, clippings) as hostile; prefer separate sources so a bad one can be deleted (`DELETE /sources/{id}`) and the wiki recompiled.
- Keep FileVault on; the Postgres volume and `workspace/` are not encrypted by the app.
- Change the default Postgres password if you ever publish Postgres beyond the dev override.
- The Google Drive connector is experimental; leave `GOOGLE_DRIVE_ENABLED=false` unless you need it, and revoke the token in your Google account when you stop.

## 6. Verification

| Control | How it is tested |
|---|---|
| Loopback-only Compose | `backend/tests/test_compose_exposure.py` |
| Ingest allowlist + symlink escape | `backend/tests/test_path_policy.py` |
| Scanning workflow contract | `backend/tests/test_security_workflow.py`; `Security` workflow in Actions |
| Prompt fencing | `backend/tests/test_prompt_injection.py`; golden-set `injection` cases (`pytest -m eval`) |
| nginx headers/CSP | `backend/tests/test_frontend_nginx.py`; manual browser check documented in PR #96 (0 CSP violations) |
| Upload path traversal | `backend/tests/test_api.py` upload tests |

## Related
- [AUDIT.md](AUDIT.md) — takeover audit that seeded M3
- [api.md](api.md) — endpoint reference
- [architecture.md](architecture.md)
