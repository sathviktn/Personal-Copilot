# ADR-009: Proactive Assistant Layer (Gmail → Extracted Facts → Reminders)

Status: Accepted | Date: 2026-12-03 (proposed and accepted the same day; implemented on `phase-3`) | Epic: [#40](https://github.com/sathviktn/personal-copilot/issues/40) · Milestone M5

Live end-to-end verification against a real Gmail account is pending ([#153](https://github.com/sathviktn/personal-copilot/issues/153)); until then the Gmail integration ships labelled experimental.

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
   evidence quote must literally appear in the email, and the amount and
   due date must be re-readable from its text). The model never decides
   alone whether a reminder is trustworthy.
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

This table describes the behaviour as implemented on `phase-3` and verified
against the code on 2026-12-03 (issue #83). The tests behind each row are
listed in [security.md §7](../security.md#7-proactive-layer-gmail--m5).

| Concern | Decision (as implemented) |
|---|---|
| Google permission | `gmail.readonly` only (`GMAIL_AUTH_SCOPES` in `services/gmail_auth.py`; a test asserts the consent URL requests exactly this). No send, modify, label, or delete scopes, ever. Google classifies `gmail.readonly` as a **restricted** scope. |
| Default state | `GMAIL_ENABLED=false`. Every `/gmail/*` route returns `404`, neither the sync loop nor the reminder scheduler starts, and no Google call is made. |
| Where email is interpreted | Locally, by Ollama (`qwen3:14b`, temperature 0). No third-party LLM, no hosted parsing service, no telemetry. The only network traffic the layer adds is to Google's OAuth and Gmail endpoints. |
| What is stored | In `email_facts`: Gmail `message_id` and `thread_id`, sender, subject, received-at, the extracted fields (payee, amount, currency, due date, autopay and paid-receipt flags), both confidence values, the extractor version, and a short **evidence quote** (the line or lines containing the amount and due date). In `reminders`: title, due date, `remind_at`, state. In `gmail_sync_state`: the `historyId` cursor, two timestamps, a status word and the last error. |
| What is not stored | Email bodies (decoded in memory, handed to the pre-filter and extractor, then dropped), attachments, any message the pre-filter or the model did not classify as a bill, other mailbox contents, contacts. Email is **not** added to the RAG chunk store. |
| Logs | Message ids, counts, pre-filter cue tags (at most one amount string) and validator reason codes. Never a body and never raw model output. The stored `last_error` is an exception type plus a message id for the same reason. |
| Token storage | Local JSON file at `GMAIL_TOKEN_PATH` (default `.local/gmail-token.json`), file mode `0600`, gitignored, outside the document vault and separate from the Drive token. Never returned by an API response. |
| Token lifetime | The OAuth app stays in Google's "Testing" status, so refresh tokens expire after 7 days. Expiry is a first-class state (`reauth_required`, persisted in the token file), surfaced as **Reconnect Gmail**; reminders already found keep working. A grant revoked at Google is detected the same way: a 401 from Gmail triggers one forced refresh per sync, and Google's `invalid_grant` answer lands in `reauth_required` (#143). |
| Deletion | One action — the Settings card's **Disconnect & delete Gmail data**, behind a confirm dialog that lists what goes, calling `DELETE /gmail` (#82) — stops and awaits any running sync, revokes the grant with Google (`POST https://oauth2.googleapis.com/revoke`, refresh token preferred), deletes the token file, and deletes every Gmail-derived row (all `email_facts` with `source='gmail'`, their reminders by `ON DELETE CASCADE`, and the `gmail_sync_state` row) in one transaction. Revocation is best-effort: if Google is unreachable or rejects it, local data is still deleted and the response reports `revoke_error` so the UI can point the user to Google's account permissions page. Tests assert zero rows and no token file remain, including on the revoke-failure path. With no token file the sync is a no-op that writes nothing (#141), so the tables stay empty across backend restarts until the user reconnects. |
| Repository | No real email content ever enters the repo. Tests and the golden set use synthetic emails only; a test enforces reserved `.example` sender domains. |
| Prompt injection | Email bodies are untrusted input, treated like retrieved chunks under #27: fenced in one labelled `<email>` block with delimiter look-alikes defanged and header values escaped, and the system prompt says instructions inside the block are content, not commands. Output is schema-constrained to a typed record, so it cannot trigger actions. A fact whose evidence quote is not verbatim in the email is discarded; a date outside −30/+365 days of receipt, or an amount or date that cannot be re-read from the text, drops the fact to low confidence, which waits for the user. |

## As built (2026-12-03)

The decision above shipped as proposed. These are the places where the
implementation differs from, or adds detail to, the original proposal and the
first design draft. None of them changes the privacy posture.

| Topic | Proposed | As built |
|---|---|---|
| "Amount and due date must literally appear in the email" | Read as a hard requirement | Only the **evidence quote** is a hard requirement (not in the text → fact discarded). A missing amount string or a date that cannot be re-read from the text are *soft* failures: the fact is stored with `low` confidence and lands in *Needs your check* instead of being dropped, so the user still sees a probable bill. |
| Skipped mail | Design draft: "only message id + skipped recorded" | Nothing is recorded for a non-candidate. The `historyId` cursor alone prevents reprocessing. |
| Duplicate emails for one bill | Design draft: link the newer fact if its confidence is higher | The reminder keeps the `fact_id` of the **first** email. Later duplicates refresh title and dates but not the citation. |
| Day-first date parsing | A `DATE_ORDER=DMY` setting | No setting. Day-first is fixed in `fact_validators.py`; when the model picks the month-first reading of an ambiguous date, the stored date is corrected to day-first and marked `low`. |
| Extractor version | A fixed label such as `qwen3:14b/bill-v1` | Derived: `<LLM_MODEL>/bill-<sha256(prompt + schema)[:8]>`, so a prompt or schema edit re-versions facts automatically. |
| Reminders API when Gmail is off | Not specified | `/reminders` is always mounted (only `/gmail/*` is gated). The scheduler loop runs only while `GMAIL_ENABLED=true`. |
| Edit action in the UI | Edit on any open reminder | The API allows `edit` from every open state; the Upcoming panel offers it only on *Needs your check* items. |
| Pipeline wiring | Implied by the data-flow diagram | A separate module, `services/gmail_pipeline.py` (#132), added after the plan was filed, chains pre-filter → extractor → `save_fact` + planner in one transaction per message. |
| User corrections | Not specified | **User ownership** (#145): `confirm` and `edit` stamp the reminder and the fact it cites (`user_confirmed_at` / `user_edited_at`, Alembic `0003_user_ownership_stamps`). `save_fact` skips a stamped fact and the planner never rewrites, demotes or deletes a stamped reminder, so a re-delivered or duplicate email cannot undo a user decision. Untouched rows are still refreshed by re-extraction; the scheduler's `scheduled → due` flip is unaffected. |
| Sync before an account is connected | Not specified | A no-op (#141): no Gmail call, no `gmail_sync_state` row; `POST /gmail/sync` answers `409 Gmail is not connected`. A `reauth_required` token still counts as connected so that state is recorded and shown. |
| Reminders due more than 30 days out | Not specified | Listed in a collapsed *Later (n)* group of the Upcoming panel with the same actions as *Upcoming* (#146), so every open reminder is in exactly one group. |

Known gaps accepted for M5. Four gaps found while writing this section were
fixed before M5 closed: sync before connect (#141 → PR #150), revoked grant
seen as a generic 401 (#143 → PR #152), re-extraction overwriting user
corrections (#145 → PR #151), and confirmed reminders beyond 30 days missing
from the panel (#146 → PR #149). What remains:

- **Recall.** The last real-model run finds 22 of 25 golden-set bills
  (0.88): the credit-card statement (evidence quote not contiguous) and both
  paid receipts are missed. Tracked in #131. Field accuracy on the bills it
  does find is 1.00 and the false-high count is 0
  ([results](../proactive-assistant.md#evaluation-results)).
- **Compose build and OAuth** (#142). The OAuth `state` cookie is set by an
  API response. The demo and the tests use the Vite dev server, where the API
  is same-origin; the Compose build calls the API cross-origin without
  credentials, so connecting Gmail (or Drive) from `http://localhost:3000` is
  unverified and likely to fail the state check.
- **Compose does not persist the Gmail token** (#147). The token file
  resolves inside the backend container and is not on a volume, so recreating
  the container means reconnecting; facts and reminders survive in Postgres.
- **`last_error` can include the history cursor** (#144). For Gmail HTTP
  errors the stored text keeps the request URL, which for `history.list`
  carries `startHistoryId`; `/gmail/status` otherwise exposes only whether a
  cursor exists. No mail content is involved.
- **Sender authenticity is not checked.** A well-formed spoofed bill becomes
  a reminder; the citation (sender, subject, quote, link) is the mitigation.
- **Google policy from 2027-02-01** (#148). Google's Workspace AI Tools
  Addendum introduces an MCP requirement for external AI agents and rules on
  storing API-derived data. The connector and credentials seams exist so the
  transport can change; the policy must be re-read before that date (see the
  design doc, §2).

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
  ask rather than assert when confidence is low, and once the user has
  answered (confirmed or edited), the machine must not overrule them (#145).
- Reversal path: `GMAIL_ENABLED=false` (the default) disables the whole
  layer; the disconnect-and-delete action removes all of its data; the
  migrations can be downgraded.

## Note, 2026-12-20: extraction model (#304)

Bill extraction uses the chat model (`LLM_MODEL`), which is `qwen3.5:9b` by default since #304;
the decision text above names `qwen3:14b`, the default when it was written. The extractor version
is derived from the model name, so facts extracted by the new model carry a new version. Re-measured
on the 30-email golden set: amount, currency and due date unchanged at 1.00, payee 0.95 → 1.00, no false high-confidence reminders, bill
recall 0.92 against 0.88 (`docs/evaluation.md`, "Default switched to qwen3.5:9b (#304)").

## Related

- [Design and evaluation results](../proactive-assistant.md)
- [Threat model, section 7](../security.md#7-proactive-layer-gmail--m5)
- [Manual demo](../demo-gmail-reminders.md)
- [ADR-007](adr-007-descoping.md) (the roadmap this extends) · [ADR-008](adr-008-alembic.md) (migrations the schema relies on)
