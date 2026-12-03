# ADR-009: Proactive Assistant Layer (Gmail → Extracted Facts → Reminders)

Status: Proposed | Date: 2026-12-03 | Epic: [#40](https://github.com/sathviktn/personal-copilot/issues/40) · Milestone M5

## Context

Personal Copilot today is purely *reactive*: it answers questions grounded
in documents the user has ingested. The product goal has always been a
"Jarvis-style" assistant, and the most valuable thing a Jarvis does is
help **before you ask** — for example, noticing that a bill arrived by
email and reminding you the day before it is due.

ADR-007 deliberately narrowed the roadmap to retrieval quality and cut
anything that added infrastructure breadth without improving the
product. A proactive layer is a direction change, so it needs its own
decision record rather than quietly growing the scope.

Constraints that do not change:

- **Local-first.** No document or email content leaves the machine except
  the unavoidable fetch *from* Gmail itself. All interpretation runs on
  the local Ollama model (ADR-004).
- **Single user, no app auth** (Phase 1 rule 10 still holds).
- **Grounding over fluency.** A reminder is a claim about the user's life;
  it must cite its source just like a chat answer does.

## Decision

Add a **proactive layer** beside the existing RAG/wiki layers, built as:

1. **A read-only Gmail connector** — OAuth scope
   `https://www.googleapis.com/auth/gmail.readonly` only, disabled by
   default (`GMAIL_ENABLED=false`), same pattern as the Google Drive
   connector. Incremental sync uses Gmail's `historyId` +
   `users.history.list` with a bounded full-sync fallback; polling, not
   push (push needs Cloud Pub/Sub, i.e. a Google-hosted component).
2. **Local structured extraction** — candidate emails are passed to
   `qwen3:14b` through Ollama with a JSON-schema-constrained prompt;
   output is validated by Pydantic and by deterministic checks (the
   amount and due date must literally appear in the email). The model
   never decides alone whether a reminder is trustworthy.
3. **Typed storage + scheduler** — extracted facts and reminders are
   typed Postgres tables created by Alembic migrations (#29 / ADR-008),
   and an in-process asyncio scheduler (the existing `SingletonTask`
   pattern) moves reminders to *due* at the right local time
   (default timezone `Australia/Melbourne`).
4. **In-app surface only in M5** — an "Upcoming" panel. Operating-system
   notifications are M7 (#42).

Full design: [docs/proactive-assistant.md](../proactive-assistant.md).

## Relationship to ADR-007

| ADR-007 position | Status after ADR-009 |
|---|---|
| Roadmap optimises for product value, not infra breadth | **Kept.** The proactive layer is a product feature; it adds no new infrastructure (same Postgres, same Ollama, same process). |
| No Terraform / Qdrant / K8s / cloud TTS | **Kept.** Nothing here reinstates them. |
| "Three phases, Phase 3 = retrieval quality" | **Extended, not reversed.** Phase 3 now has two tracks: the retrieval-quality track (shipped core, eval-gated reranking) and the proactive track (M5). |
| Connectors limited to local folder + experimental Drive | **Partially reversed.** One new external source (Gmail, read-only). Other sources (Outlook, calendar, SMS, Slack) stay out of scope until M5 is proven. |
| "Every cut is one ADR away from reinstatement" | This ADR is that mechanism being used once, explicitly. |

## Privacy and data handling

| Concern | Decision |
|---|---|
| Google permission | `gmail.readonly` only. No send, modify, label, or delete scopes, ever. Google classifies `gmail.readonly` as a **restricted** scope. |
| Where email is interpreted | Locally, by Ollama. No third-party LLM, no hosted parsing service, no telemetry. |
| What is stored | Message identifiers (`message_id`, `thread_id`), sender, subject, received-at, the extracted fields, and a short **evidence quote** (the sentence that contains the amount / due date). Full email bodies are processed in memory and **not persisted** in M5. |
| What is not stored | Full bodies, attachments, other mailbox contents, contacts. Email is **not** added to the RAG chunk store in M5. |
| Token storage | Local JSON file outside the document vault (e.g. `.local/gmail-token.json`), gitignored, separate from the Drive token. |
| Deletion | One action — the Settings card's **Disconnect & delete Gmail data**, behind a confirm dialog that lists what goes, calling `DELETE /gmail` (#82) — stops any running sync, revokes the grant with Google (`POST https://oauth2.googleapis.com/revoke`, refresh token preferred), deletes the token file, and deletes every Gmail-derived row (the `gmail_sync_state` row and all `email_facts` with `source='gmail'`; their reminders go by `ON DELETE CASCADE`) in one transaction. Revocation is best-effort: if Google is unreachable or rejects it, local data is still deleted and the response reports `revoke_error` so the UI can point the user to Google's account permissions page. Tests assert zero rows and no token file remain, including on the revoke-failure path. |
| Repository | No real email content ever enters the repo. Tests and the golden set use synthetic emails only. |
| Prompt injection | Email bodies are untrusted input, treated exactly like retrieved chunks under #27: delimited, labelled as data, and the extraction prompt ignores instructions inside them. Extraction output can only produce a typed record — it cannot trigger actions. |

## Alternatives considered

- **IMAP with an app password** — avoids Google OAuth verification, but an
  app password grants full mailbox access (the same password also works
  for SMTP send) and is a long-lived secret; weaker than a scoped,
  revocable OAuth token. Rejected.
- **Gmail push notifications (`users.watch` + Pub/Sub)** — near-real-time
  but requires a Google Cloud Pub/Sub topic and a reachable endpoint.
  Bills are not latency-sensitive (hours are fine). Rejected for M5.
- **Index all email into RAG and let chat answer "what bills do I have?"**
  — reactive, unbounded storage of private mail, and no scheduling.
  Rejected for M5; could be revisited separately.
- **Cloud LLM for extraction** — better accuracy, violates local-first.
  Rejected.
- **Rules-only extraction (regex)** — brittle across billers. Used only as
  a *pre-filter* and as *validators*, not as the extractor.

## Consequences

- Positive: the assistant becomes useful without being asked; the
  extraction golden set adds a second, measurable eval surface;
  everything stays local and deletable.
- Negative: first external write-free-but-read-sensitive integration;
  Google OAuth for a restricted scope has operational friction — the app
  deliberately stays in Google's "Testing" status, so refresh tokens
  expire after 7 days and the user reconnects weekly (see "Decisions
  (2026-12-03)" in the design doc); local 14B extraction will make mistakes, so the UI must
  ask rather than assert when confidence is low.
- Reversal path: `GMAIL_ENABLED=false` (the default) disables the whole
  layer; the disconnect-and-delete action removes all of its data; the
  migrations can be downgraded.
