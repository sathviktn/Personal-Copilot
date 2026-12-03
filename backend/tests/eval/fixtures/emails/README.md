# Synthetic email fixtures — synthetic only, never real mail

Every file in this folder is a **hand-written, fictional email** used by the
bill-extraction golden set (`tests/eval/test_extraction_fast.py` and
`test_extraction_real.py`, issue #74). Payees, addresses, account numbers,
amounts and senders are invented; sender domains end in `.example`,
`.example.com` or `.example.com.au` (reserved names) and a test enforces
that. **Never paste, forward, anonymise or "lightly edit" a real email into
this folder** — ADR-009 promises no real mail content ever enters the repo.

## File shape

One JSON object per file, validated by `EmailFixture` in
`tests/eval/extraction_golden_set.py`:

| Field | Meaning |
|---|---|
| `id` | Stable, unique; also the filename and the pytest id |
| `category` | One of the design-doc categories (`au_utility`, `telco`, `council_rates`, `strata`, `insurance_renewal`, `credit_card_statement`, `direct_debit_notice`, `overdue_final_notice`, `past_due`, `payment_receipt`, `marketing_prices`, `newsletter`, `us_format_date`, `ambiguous_dmy_mdy`, `foreign_currency`, `no_due_date`, `html_only`, `prompt_injection`, `duplicate_reminder`); every category must have ≥ 1 fixture |
| `from`, `subject`, `received_at` | Headers; `received_at` is ISO-8601 **with** a UTC offset |
| `body_text` / `body_html` | At least one; `html_only` cases set `body_text` to `null` |
| `notes` | Optional, for humans: what this case is trying to catch |
| `expected` | `{"kind": "none"}` or a `BillFact`-shaped object: `payee`, `amount` (string, 2 dp), `currency` (ISO 4217), `due_date` (ISO date or `null`), `is_autopay`, `is_paid_receipt`, `evidence` (verbatim substring of the body), `confidence` (`high`/`low` — the band the validators should assign), `dedupe_group` (fixtures of the same bill share a tag) |

## Adding a case

1. Pick the category it stresses; invent payee, address and numbers.
2. Make `evidence` a verbatim substring and keep the amount literally in the body
   (the fast tier asserts both).
3. Run `uv run pytest tests/eval/test_extraction_fast.py` — it must stay green
   against the oracle stub, which proves the fixture is self-consistent.
