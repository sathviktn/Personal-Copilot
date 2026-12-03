"""Fast, deterministic tier of the bill-extraction golden set (#74).

Runs on every ``pytest`` / CI without Ollama or Postgres. The extractor is
stubbed in two ways, each proving a different thing:

* :class:`OracleExtractor` returns each fixture's *expected* fact. Against
  it, every metric must be perfect — which proves the fixtures and the
  harness agree with each other (ids unique, categories covered, amounts
  and evidence really present in the bodies, dedupe groups consistent).
* :class:`EverythingIsABillExtractor` returns a high-confidence bill for
  every email. Against it, precision must drop and the false-high gate
  must fire — which proves the metrics actually compute rather than
  trivially passing.

The real extractor from #76 is exercised by ``test_extraction_real.py``
(``pytest -m eval``), which shares these fixtures and this harness.
"""

from datetime import date
from decimal import Decimal

import pytest

from tests.eval.extraction_golden_set import (
    REQUIRED_CATEGORIES,
    BillExpectation,
    EmailFixture,
    load_fixtures,
    strip_html,
)
from tests.eval.extraction_harness import (
    ExtractionOutput,
    dedupe_key,
    evaluate,
    would_remind,
)

FIXTURES = load_fixtures()
BILL_FIXTURES = [f for f in FIXTURES if f.expected.kind == "bill"]
NONE_FIXTURES = [f for f in FIXTURES if f.expected.kind == "none"]


class OracleExtractor:
    """Stub that answers with the fixture's own expectation (ground truth)."""

    def __init__(self) -> None:
        self._by_id = {f.id: f.expected for f in FIXTURES}

    async def extract(self, message: EmailFixture) -> ExtractionOutput:
        expected = self._by_id[message.id]
        if isinstance(expected, BillExpectation):
            return ExtractionOutput.model_validate(expected.model_dump())
        return ExtractionOutput(kind="none")


class EverythingIsABillExtractor:
    """Stub that hallucinates a confident bill for every email."""

    async def extract(self, message: EmailFixture) -> ExtractionOutput:
        return ExtractionOutput(
            kind="bill",
            payee="Hallucinated Pty Ltd",
            amount=Decimal("1.00"),
            currency="AUD",
            due_date=date(2027, 1, 1),
            is_autopay=False,
            is_paid_receipt=False,
            confidence="high",
        )


# ---------------------------------------------------------------------------
# Fixture integrity: the golden set must be internally consistent
# ---------------------------------------------------------------------------


def test_at_least_25_cases_with_unique_ids() -> None:
    """Acceptance criterion: ≥ 25 synthetic cases, each addressable by id."""
    ids = [f.id for f in FIXTURES]
    assert len(ids) >= 25, len(ids)
    assert len(set(ids)) == len(ids), "duplicate fixture ids"


def test_every_design_doc_category_is_covered() -> None:
    """Every category listed in docs/proactive-assistant.md §Evaluation plan."""
    covered = {f.category for f in FIXTURES}
    assert REQUIRED_CATEGORIES <= covered, REQUIRED_CATEGORIES - covered


def test_positives_and_negatives_both_present() -> None:
    assert len(BILL_FIXTURES) >= 15
    assert len(NONE_FIXTURES) >= 5


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda f: f.id)
def test_fixture_is_well_formed(fixture: EmailFixture) -> None:
    """received_at is tz-aware, a body exists, and senders are fictional."""
    assert fixture.received_at.tzinfo is not None
    assert fixture.received_at.utcoffset() is not None
    assert fixture.body_text or fixture.body_html, "fixture needs a body"
    # Fictional domains only — never real billers' mail.
    assert fixture.from_.endswith((".example", ".example.com", ".example.com.au"))


@pytest.mark.parametrize("fixture", BILL_FIXTURES, ids=lambda f: f.id)
def test_bill_amount_and_evidence_appear_in_body(fixture: EmailFixture) -> None:
    """Mirrors validators 1 and 2 of the design: evidence and amount are verbatim."""
    expected = fixture.expected
    assert isinstance(expected, BillExpectation)
    body = fixture.body_text or strip_html(fixture.body_html or "")
    assert expected.evidence in body, f"{fixture.id}: evidence not verbatim"
    assert f"{expected.amount:,.2f}" in body or f"{expected.amount:.2f}" in body


def test_dedupe_groups_share_a_key_and_differ_across_groups() -> None:
    """Original + reminder + final notice of one bill → one dedupe key (#77)."""
    keys_by_group: dict[str, set[str]] = {}
    for fixture in BILL_FIXTURES:
        expected = fixture.expected
        assert isinstance(expected, BillExpectation)
        if expected.dedupe_group:
            key = dedupe_key(ExtractionOutput.model_validate(expected.model_dump()))
            keys_by_group.setdefault(expected.dedupe_group, set()).add(key)
    assert keys_by_group, "at least one duplicate-reminder group expected"
    for group, keys in keys_by_group.items():
        assert len(keys) == 1, f"group {group} yields {len(keys)} dedupe keys"
    all_keys = [next(iter(k)) for k in keys_by_group.values()]
    assert len(set(all_keys)) == len(all_keys), "distinct groups collided"


def test_html_only_fixture_has_no_text_body() -> None:
    html_only = [f for f in FIXTURES if f.category == "html_only"]
    assert html_only
    for fixture in html_only:
        assert fixture.body_text is None and fixture.body_html


def test_paid_receipts_never_remind() -> None:
    receipts = [f for f in FIXTURES if f.category == "payment_receipt"]
    assert receipts
    for fixture in receipts:
        expected = fixture.expected
        assert isinstance(expected, BillExpectation) and expected.is_paid_receipt
        assert not would_remind(ExtractionOutput.model_validate(expected.model_dump()))


# ---------------------------------------------------------------------------
# Harness: metrics are perfect against the oracle, imperfect against a liar
# ---------------------------------------------------------------------------


async def test_oracle_extractor_scores_perfectly() -> None:
    metrics = await evaluate(FIXTURES, OracleExtractor())

    assert metrics.cases == len(FIXTURES)
    assert metrics.bill_precision == 1.0
    assert metrics.bill_recall == 1.0
    assert metrics.amount_exact_match == 1.0
    assert metrics.currency_exact_match == 1.0
    assert metrics.due_date_exact_match == 1.0
    assert metrics.payee_normalised_match == 1.0
    assert metrics.false_high_confidence_on_negatives == 0
    assert metrics.mismatches == []


async def test_hallucinating_extractor_is_caught() -> None:
    metrics = await evaluate(FIXTURES, EverythingIsABillExtractor())

    assert metrics.bill_recall == 1.0  # it never says "none"
    assert metrics.bill_precision < 1.0
    assert metrics.amount_exact_match < 1.0
    assert metrics.false_high_confidence_on_negatives == len(
        [f for f in FIXTURES if not would_remind_expected(f)]
    )
    assert metrics.mismatches


def would_remind_expected(fixture: EmailFixture) -> bool:
    """Whether the fixture's ground truth would produce a reminder."""
    expected = fixture.expected
    if isinstance(expected, BillExpectation):
        return would_remind(ExtractionOutput.model_validate(expected.model_dump()))
    return False
