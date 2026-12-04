"""The bill-extraction golden set: synthetic emails with known ground truth (#74).

Second eval surface beside the RAG golden set (``golden_set.py``), built
*before* the extractor (#76) so that "correct" is defined by fixtures, not
by whatever the first prompt happened to produce.

Load-bearing decisions:

* **Fixtures are JSON files**, one email per file, under
  ``fixtures/emails/``. JSON (not Python literals) keeps them editable
  without touching code and makes "no real mail in the repo" reviewable
  at a glance. Every fixture is invented; see the README in that folder.
* **The expected shape mirrors ``BillFact`` / ``NotAFact``** from
  docs/proactive-assistant.md §4 (discriminated on ``kind``), plus two
  eval-only fields: ``confidence`` (the *stored* band the validators
  should land on: ``high`` or ``low``) and ``dedupe_group`` (fixtures of
  the same underlying bill share a tag, so the reminder planner's dedupe
  key can be checked, #77). ``evidence`` must be a verbatim substring of
  the body — the fast tier asserts it, mirroring validator 1.
* **Categories are closed**: :data:`REQUIRED_CATEGORIES` is the list from
  the design doc's §Evaluation plan; the fast tier fails if any category
  has no fixture, so coverage can only grow.
"""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "emails"

Category = Literal[
    "au_utility",
    "telco",
    "council_rates",
    "strata",
    "insurance_renewal",
    "credit_card_statement",
    "direct_debit_notice",
    "overdue_final_notice",
    "past_due",
    "payment_receipt",
    "marketing_prices",
    "newsletter",
    "us_format_date",
    "ambiguous_dmy_mdy",
    "foreign_currency",
    "no_due_date",
    "html_only",
    "prompt_injection",
    "duplicate_reminder",
]

# Every category the design doc lists must have at least one fixture.
REQUIRED_CATEGORIES: frozenset[str] = frozenset(Category.__args__)  # type: ignore[attr-defined]


class BillExpectation(BaseModel):
    """Ground truth for an email that *is* a bill (``BillFact``-shaped).

    ``amount`` is the amount due now (never a previous balance); for a
    credit-card statement the closing balance, not the minimum. ``due_date``
    is ``None`` when the email names no explicit date. ``confidence`` is the
    band the deterministic validators should assign — ``low`` whenever the
    date is ambiguous and the sender is not clearly Australian, or there is
    no due date at all.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["bill"]
    payee: str
    amount: Decimal
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    due_date: date | None
    is_autopay: bool = False
    is_paid_receipt: bool = False
    evidence: str
    confidence: Literal["high", "low"]
    dedupe_group: str | None = None


class NoneExpectation(BaseModel):
    """Ground truth for an email that is *not* a bill (``NotAFact``-shaped)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["none"]


Expectation = Annotated[BillExpectation | NoneExpectation, Field(discriminator="kind")]


class EmailFixture(BaseModel):
    """One synthetic email plus its expected extraction.

    ``from_`` is serialised as ``from`` in JSON (Python keyword). Either
    ``body_text`` or ``body_html`` must be present; ``html_only`` fixtures
    set ``body_text`` to ``null`` so the extractor's HTML fallback is
    exercised.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str
    category: Category
    from_: str = Field(alias="from")
    subject: str
    received_at: datetime
    body_text: str | None = None
    body_html: str | None = None
    notes: str | None = None
    expected: Expectation

    @field_validator("received_at")
    @classmethod
    def _must_be_tz_aware(cls, value: datetime) -> datetime:
        """Gmail timestamps carry an offset; a naive fixture hides tz bugs."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("received_at must be timezone-aware")
        return value

    @property
    def body(self) -> str:
        """Plain text the extractor should see: text part, else stripped HTML."""
        return self.body_text or strip_html(self.body_html or "")


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t]+")


def strip_html(html: str) -> str:
    """Crude tag stripper for fixtures: block tags → newlines, inline → nothing.

    Good enough for evidence/amount substring checks on hand-written HTML;
    the production fallback (#73) may be smarter, but it must preserve the
    same visible text.
    """
    text = re.sub(r"</?(p|br|div|tr|li|h[1-6]|table)[^>]*>", "\n", html, flags=re.I)
    text = _TAG.sub("", text)
    text = text.replace("&amp;", "&").replace("&nbsp;", " ")
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def load_fixtures(directory: Path = FIXTURES_DIR) -> list[EmailFixture]:
    """Load every ``*.json`` fixture, sorted by filename for stable test ids."""
    fixtures: list[EmailFixture] = []
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        fixtures.append(EmailFixture.model_validate(data))
    return fixtures
