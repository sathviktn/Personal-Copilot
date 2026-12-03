"""Metrics harness for the bill-extraction golden set (#74).

Computes the numbers docs/proactive-assistant.md §Evaluation plan asks for,
over any object satisfying :class:`Extractor`:

* **bill precision / recall** — "is this email a bill?" as a binary task;
* **field exact-match** for ``amount``, ``currency``, ``due_date`` and a
  normalised match for ``payee``, over cases where both sides say "bill";
* **false high-confidence reminders on negatives** — the hard gate: an
  email that should *not* produce a reminder (not a bill, or a paid
  receipt) but came back as a high-confidence, non-receipt bill.

Also home of :func:`dedupe_key`, the planner's cross-message identity
(``sha256(normalised payee | amount | currency | due_date)``), so fixtures
tagged with the same ``dedupe_group`` can be checked to collapse into one
reminder.

The extractor contract is a tiny :class:`Extractor` Protocol so this file
has no dependency on ``app/`` today; #76 adapts its real extractor to it
in ``test_extraction_real.py``.
"""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from tests.eval.extraction_golden_set import (
    BillExpectation,
    EmailFixture,
    NoneExpectation,
)


class ExtractionOutput(BaseModel):
    """What the harness needs from an extractor, per email.

    A flattened ``ExtractedFact`` plus the *stored* confidence band
    (``high`` / ``low``) that the validators assign. ``kind == "none"`` leaves
    every other field unset.
    """

    model_config = ConfigDict(extra="ignore")

    kind: Literal["bill", "none"]
    payee: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    due_date: date | None = None
    is_autopay: bool = False
    is_paid_receipt: bool = False
    confidence: Literal["high", "low"] | None = None


class Extractor(Protocol):
    """The interface #76's extractor must satisfy to be scored here.

    ``message`` carries ``from_``, ``subject``, ``received_at``,
    ``body_text`` / ``body_html`` and ``body`` (text, HTML-stripped).
    """

    async def extract(self, message: EmailFixture) -> ExtractionOutput: ...


@dataclass
class ExtractionMetrics:
    """Aggregate scores plus a per-case list of what went wrong."""

    cases: int = 0
    true_positives: int = 0
    false_positives: int = 0
    false_negatives: int = 0
    amount_matches: int = 0
    currency_matches: int = 0
    due_date_matches: int = 0
    payee_matches: int = 0
    false_high_confidence_on_negatives: int = 0
    mismatches: list[str] = field(default_factory=list)

    @property
    def bill_precision(self) -> float:
        return _ratio(self.true_positives, self.true_positives + self.false_positives)

    @property
    def bill_recall(self) -> float:
        return _ratio(self.true_positives, self.true_positives + self.false_negatives)

    @property
    def amount_exact_match(self) -> float:
        return _ratio(self.amount_matches, self.true_positives)

    @property
    def currency_exact_match(self) -> float:
        return _ratio(self.currency_matches, self.true_positives)

    @property
    def due_date_exact_match(self) -> float:
        return _ratio(self.due_date_matches, self.true_positives)

    @property
    def payee_normalised_match(self) -> float:
        return _ratio(self.payee_matches, self.true_positives)

    def summary(self) -> str:
        """One-line report for test output and the eval log."""
        return (
            f"cases={self.cases} precision={self.bill_precision:.2f} "
            f"recall={self.bill_recall:.2f} amount={self.amount_exact_match:.2f} "
            f"currency={self.currency_exact_match:.2f} "
            f"due_date={self.due_date_exact_match:.2f} "
            f"payee={self.payee_normalised_match:.2f} "
            f"false_high={self.false_high_confidence_on_negatives}"
        )


def _ratio(numerator: int, denominator: int) -> float:
    """Safe ratio; an empty denominator counts as a perfect score of 1.0."""
    return numerator / denominator if denominator else 1.0


def normalise_payee(payee: str) -> str:
    """Case-fold, drop punctuation and company suffixes so 'ACME Pty Ltd' == 'Acme'."""
    text = re.sub(r"[^a-z0-9 ]", " ", payee.lower())
    words = [w for w in text.split() if w not in _PAYEE_NOISE]
    return " ".join(words)


_PAYEE_NOISE = frozenset({"pty", "ltd", "limited", "inc", "llc", "co", "the"})


def would_remind(output: ExtractionOutput) -> bool:
    """A reminder is scheduled only for a high-confidence, unpaid bill."""
    return (
        output.kind == "bill"
        and output.confidence == "high"
        and not output.is_paid_receipt
    )


def dedupe_key(output: ExtractionOutput) -> str:
    """Planner identity for a bill across messages (design doc §Schema)."""
    raw = "|".join(
        [
            normalise_payee(output.payee or ""),
            f"{output.amount:.2f}" if output.amount is not None else "",
            output.currency or "",
            output.due_date.isoformat() if output.due_date else "",
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _score_fields(
    fixture_id: str,
    expected: BillExpectation,
    got: ExtractionOutput,
    metrics: ExtractionMetrics,
) -> None:
    """Field-level comparison for a true positive; records each mismatch."""
    checks = {
        "amount": (expected.amount, got.amount),
        "currency": (expected.currency, got.currency),
        "due_date": (expected.due_date, got.due_date),
    }
    for name, (want, have) in checks.items():
        if want == have:
            attr = f"{name}_matches"
            setattr(metrics, attr, getattr(metrics, attr) + 1)
        else:
            metrics.mismatches.append(
                f"{fixture_id}: {name} expected {want!r}, got {have!r}"
            )
    if normalise_payee(expected.payee) == normalise_payee(got.payee or ""):
        metrics.payee_matches += 1
    else:
        metrics.mismatches.append(
            f"{fixture_id}: payee expected {expected.payee!r}, got {got.payee!r}"
        )


def _score_case(
    fixture: EmailFixture, got: ExtractionOutput, m: ExtractionMetrics
) -> None:
    """Classify one case as TP/FP/FN and apply the false-high gate."""
    expected = fixture.expected
    expected_remind = isinstance(expected, BillExpectation) and would_remind(
        ExtractionOutput.model_validate(expected.model_dump())
    )
    if not expected_remind and would_remind(got):
        m.false_high_confidence_on_negatives += 1
        m.mismatches.append(f"{fixture.id}: high-confidence reminder on a negative")

    if isinstance(expected, NoneExpectation):
        if got.kind == "bill":
            m.false_positives += 1
            m.mismatches.append(f"{fixture.id}: expected none, got bill")
        return
    if got.kind != "bill":
        m.false_negatives += 1
        m.mismatches.append(f"{fixture.id}: expected bill, got none")
        return
    m.true_positives += 1
    _score_fields(fixture.id, expected, got, m)


async def evaluate(
    fixtures: list[EmailFixture], extractor: Extractor
) -> ExtractionMetrics:
    """Run ``extractor`` over every fixture and aggregate the metrics."""
    metrics = ExtractionMetrics()
    for fixture in fixtures:
        metrics.cases += 1
        got = await extractor.extract(fixture)
        _score_case(fixture, got, metrics)
    return metrics
