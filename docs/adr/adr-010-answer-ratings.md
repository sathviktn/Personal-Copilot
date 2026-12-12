# ADR-010: Answer ratings that feed the golden set

Status: Proposed | Date: 2026-12-12 | Issue: [#296](https://github.com/sathviktn/personal-copilot/issues/296) · Milestone M13

## Context

Every answer records a trace (#184): the question, the tier that answered, the passages it read
(as references, never text) and the stage timings. A saved answer is a `messages` row with its
text and citations. Nothing connects a bad real answer back to the 42-question golden set that
gates answer quality (`docs/evaluation.md`), so that set grows only when someone thinks of a
question.

#296 asks for a small local loop: rate an answer, review the rated ones, and turn a bad one into
a golden-set candidate. Three facts of the current code shape the design:

- Traces do not last. They are pruned after `TRACE_RETENTION_DAYS` (default 30), and
  `TRACE_RETENTION_DAYS=0` turns tracing off. Saved messages last until their conversation is
  deleted.
- The chat does not know a saved answer's id. `useChat` saves the assistant turn with
  `POST /conversations/{id}/messages` but ignores the `MessageOut` it gets back. Messages loaded
  from the backend do carry their ids.
- The golden set must stay synthetic. Its cases point at the 24 made-up files in
  `backend/tests/eval/golden_corpus.py`, and the repository is public. A rated answer is about
  the owner's real documents.

Constraints that do not change: local only, single user, no app login (CLAUDE.md rule 10), and
nothing is sent anywhere.

## Decision

### Data: an `answer_ratings` table, one row per rated answer

| Column | Type | Notes |
|---|---|---|
| `message_id` | UUID, primary key, FK `messages.id` `ON DELETE CASCADE` | one rating per answer; deleting the chat deletes it |
| `rating` | smallint, `CHECK (rating IN (-1, 1))` | thumbs down / up |
| `note` | text, nullable, at most 500 characters | what the owner expected; may name real facts |
| `created_at`, `updated_at` | timestamptz | |

One Alembic revision (`0006_answer_ratings`). Changing a rating updates the row; removing it
deletes the row. Only assistant messages can be rated (checked at the API edge).

### API

- `PUT /conversations/{conversation_id}/messages/{message_id}/rating` with
  `{"rating": "up" | "down", "note": "..."}`: create or replace. 404 if the message is not an
  assistant turn of that conversation.
- `DELETE` on the same path: remove the rating.
- `MessageOut` gains `rating` and `note`, so a reloaded chat shows its ratings.

These are ordinary chat routes, under the existing Host, Origin and size guards (#98, #99,
#101), like the conversation routes they sit beside. They are not behind the admin token: rating
is something the user does in the chat.

### Chat UI

A thumbs up / thumbs down pair under each saved assistant answer, with an optional note field
that opens after a thumbs down. `useChat` keeps the `id` from the `MessageOut` returned when an
answer is saved, so answers become ratable as soon as they are saved. A chat that is never saved
to the backend cannot be rated; the controls are hidden there.

### Review on the admin page

`GET /admin/ratings` (token-gated, 404 while `ADMIN_API_ENABLED=false`, like every `/admin/*`
route since #161) lists rated answers, thumbs down first, newest first within each group: the
question (the user turn before the answer), the answer, its citations, the note, and the trace
when one still exists (tier, passages and timings; "trace pruned" otherwise). The admin page
(#185) gets a Ratings section that reads it.

### Promotion: a candidate to copy, never a commit

`GET /admin/ratings/{message_id}/candidate` returns a golden-set case in the format of
`backend/tests/eval/golden_set.py`, for the owner to review:

- `question` from the user turn; `kind` `grounded`, or `refusal` when the answer was the refusal
  sentence and was rated up;
- `expected_sources` from the citations of an answer rated up; empty for one rated down (the
  owner fills it in);
- `expected_any_keywords` from the specific facts of an answer rated up, using the same anchor
  rule as citations (`citations.answer_anchors`); empty for one rated down, with the note
  alongside as the hint.

The admin page shows it with a Copy button. Nothing is written to disk by the server, and
nothing is added to the golden set automatically.

### Keeping private text out of the repository

A candidate built from real documents names real files and facts. Three things keep it out of
git by default:

1. The server never writes a candidate into the repository; the owner copies it by hand.
2. The candidate carries a `"private": true` marker and a comment line saying it must be
   rewritten against the synthetic corpus before it is added.
3. The golden-set fast gate indexes only the synthetic corpus and checks that each case's
   expected file is retrieved (`test_golden_set_fast.py`), so a pasted case that names a real
   file fails CI. The build adds an explicit test: every `expected_sources` entry must be a file
   of `EVAL_CORPUS`, and no case may carry `"private": true`.

The useful part of a bad answer is its shape (a paraphrase that was refused, a two-file question
that cited one file). The owner rewrites that shape against the synthetic corpus, the same way
the existing 42 cases were written.

### Retention and erasure

- A rating lives with its message: deleting the conversation deletes it (cascade).
- Trace pruning does not touch ratings. A rating whose trace was pruned still shows its question,
  answer, citations and note; only the passage detail is gone.
- `POST /admin/reset` deletes ratings with everything else. `DELETE /admin/conversations`
  deletes them through the cascade.
- `docs/security.md` gains one line: notes are stored locally in Postgres, like messages.

## Options considered

| Option | For | Against |
|---|---|---|
| **Own table keyed by message (chosen)** | Lives as long as the answer; one cascade erases it; `messages` stays unchanged | One more table and migration |
| Columns on `messages` | No join | Widens a hot table for a rare field; a rating would need two nullable columns that mean nothing on user turns |
| Columns on `answer_traces` | Passage detail at hand | Pruned after 30 days and absent with tracing off, so ratings would vanish |
| Server writes candidates to `.local/golden-candidates/` | One command builds a batch | A web route that writes files; the copy step is where the owner decides anyway |
| Auto-append candidates to the golden set | Fastest loop | Would put real document text in a public repository; breaks the synthetic-corpus rule |

## Consequences

- The golden set grows from real failures, with the owner rewriting each one. #297 (about 100
  questions) can draw on it.
- One migration, four routes, a chat control and an admin section, all tested first. Nothing
  changes for a user who never rates an answer.
- Ratings say what the owner thought, not what is true; they feed review, never a metric on
  their own. A rating-based score is out of scope until #295 has measured the judge against hand
  labels.

## Open questions for the owner

1. Should thumbs up be offered at all, or only thumbs down? Up-rated answers make easy
   regression cases, but they are many and say less.
2. Should a candidate also be offered from the admin trace view for answers that were never
   rated, or only from ratings?
