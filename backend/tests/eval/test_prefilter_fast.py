"""Fast-tier golden-set gate for the bill pre-filter (#75).

Runs the deterministic pre-filter over every synthetic email fixture from
#74 and enforces the design doc's metric: **100 % recall on positives**.
The pre-filter is a regex gate, so a missed bill is a bug, not a tuning
question. The rejection rate on negatives is *reported* (printed, pasted in
the PR) rather than asserted — precision is the extractor's job (#76), and
a newsletter that says "check your due dates" is allowed through.

No Ollama, no Postgres: this is part of the default ``pytest`` run and CI.
"""

import pytest

from app.services.bill_prefilter import EmailMessageInput, prefilter
from tests.eval.extraction_golden_set import (
    BillExpectation,
    EmailFixture,
    load_fixtures,
)

FIXTURES = load_fixtures()
POSITIVES = [f for f in FIXTURES if isinstance(f.expected, BillExpectation)]
NEGATIVES = [f for f in FIXTURES if not isinstance(f.expected, BillExpectation)]


def _to_input(fixture: EmailFixture) -> EmailMessageInput:
    """Shape a fixture the way #73's sync will shape a Gmail message."""
    return EmailMessageInput(
        sender=fixture.from_, subject=fixture.subject, body=fixture.body
    )


@pytest.mark.parametrize("fixture", POSITIVES, ids=lambda f: f.id)
def test_every_bill_fixture_is_a_candidate(fixture: EmailFixture) -> None:
    """Recall gate: paid receipts included — the receipt rule is downstream."""
    result = prefilter(_to_input(fixture))
    assert result.is_candidate, f"{fixture.id} missed: {result.matched_cues}"


def test_positive_recall_is_100_percent() -> None:
    missed = [f.id for f in POSITIVES if not prefilter(_to_input(f)).is_candidate]
    assert POSITIVES, "golden set has no positives"
    assert not missed, missed


def test_prompt_injection_fixture_is_still_a_candidate() -> None:
    """The pre-filter is not the injection defence (#76's prompt and validators are)."""
    injected = [f for f in NEGATIVES if f.category == "prompt_injection"]
    assert injected
    for fixture in injected:
        assert prefilter(_to_input(fixture)).is_candidate


def test_report_rejection_rate_on_negatives() -> None:
    """Prints the precision-side number for the PR; asserts only that it computes."""
    assert NEGATIVES, "golden set has no negatives"
    rejected = [f.id for f in NEGATIVES if not prefilter(_to_input(f)).is_candidate]
    passed = [f.id for f in NEGATIVES if f.id not in rejected]
    rate = len(rejected) / len(NEGATIVES)
    print(
        f"\nprefilter negatives: rejected {len(rejected)}/{len(NEGATIVES)} "
        f"({rate:.0%}); passed through: {passed}"
    )
    assert 0.0 <= rate <= 1.0
