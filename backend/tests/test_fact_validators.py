"""Unit tests for the deterministic bill validators (#76, design doc §4).

Every validator is a pure function over the model's output and the email
text — no LLM, no database — so each is tested in isolation with a positive
and a negative input, and the stored-confidence rule is pinned by a table.
"""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.services.fact_validators import (
    ValidationReport,
    amount_in_text,
    compute_confidence,
    date_candidates,
    due_date_in_window,
    evidence_in_text,
    is_au_sender,
    validate_bill,
)

RECEIVED = datetime(2026, 12, 3, 3, 0, tzinfo=timezone.utc)
BODY = (
    "Hi Jordan,\n\nYour electricity bill is ready.\n\n"
    "Amount due: $184.20\nDue date: 17 December 2026\n\nSouthbank Energy"
)


# ---------------------------------------------------------------------------
# Validator 1 — evidence is a verbatim substring
# ---------------------------------------------------------------------------


def test_evidence_verbatim_substring_passes() -> None:
    assert evidence_in_text("Amount due: $184.20\nDue date: 17 December 2026", BODY)


def test_evidence_tolerates_whitespace_differences_only() -> None:
    """The model often folds newlines into spaces; that is still verbatim."""
    assert evidence_in_text("Amount due: $184.20 Due date: 17 December 2026", BODY)


def test_evidence_paraphrase_fails() -> None:
    assert not evidence_in_text("You owe $184.20 by 17 Dec", BODY)


def test_empty_evidence_fails() -> None:
    assert not evidence_in_text("   ", BODY)


# ---------------------------------------------------------------------------
# Validator 2 — the amount string appears in the text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "text"),
    [
        (Decimal("184.20"), BODY),
        (Decimal("1250.00"), "Total levy payable: $1,250.00"),
        (Decimal("15.99"), "Betrag: 15.99 EUR"),
        (Decimal("450"), "Amount due: $450 today"),
    ],
)
def test_amount_present(amount: Decimal, text: str) -> None:
    assert amount_in_text(amount, text)


def test_amount_absent_fails() -> None:
    assert not amount_in_text(Decimal("0.01"), BODY)


# ---------------------------------------------------------------------------
# Validator 3 — day-first date re-parse
# ---------------------------------------------------------------------------


def test_textual_and_iso_dates_are_unambiguous() -> None:
    found = date_candidates("Due: 17 December 2026, paid 2026-12-01, Dec 5, 2026")
    parsed = {(c.day_first, c.month_first, c.ambiguous) for c in found}
    assert (date(2026, 12, 17), date(2026, 12, 17), False) in parsed
    assert (date(2026, 12, 1), date(2026, 12, 1), False) in parsed
    assert (date(2026, 12, 5), date(2026, 12, 5), False) in parsed


def test_numeric_date_is_parsed_day_first_and_flagged_ambiguous() -> None:
    (cand,) = date_candidates("Due: 03/04/2027")
    assert cand.day_first == date(2027, 4, 3)
    assert cand.month_first == date(2027, 3, 4)
    assert cand.ambiguous


def test_numeric_date_valid_only_month_first_is_unambiguous() -> None:
    (cand,) = date_candidates("Due date: 12/15/2026")
    assert cand.day_first == date(2026, 12, 15)
    assert cand.month_first == date(2026, 12, 15)
    assert not cand.ambiguous


def test_numeric_date_same_both_ways_is_unambiguous() -> None:
    (cand,) = date_candidates("Due: 05/05/2027")
    assert not cand.ambiguous


def test_no_dates_found() -> None:
    assert date_candidates("no dates here, just $5.00") == []


@pytest.mark.parametrize(
    ("sender", "expected"),
    [
        ("billing@southbankenergy.example.com.au", True),
        ("rates@council.vic.gov.au", True),
        ("invoices@pixelforge.example", False),
        ("billing@cloudcrate.example.com", False),
    ],
)
def test_is_au_sender(sender: str, expected: bool) -> None:
    assert is_au_sender(sender) is expected


# ---------------------------------------------------------------------------
# Validator 4 — sane window relative to received_at
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("due", "expected"),
    [
        (date(2026, 12, 17), True),
        (date(2026, 11, 10), True),  # 23 days past: an overdue notice
        (date(2026, 10, 1), False),  # > 30 days past
        (date(2027, 12, 3), True),  # exactly 365 days ahead
        (date(2099, 1, 1), False),  # injection favourite
    ],
)
def test_due_date_window(due: date, expected: bool) -> None:
    assert due_date_in_window(due, RECEIVED) is expected


# ---------------------------------------------------------------------------
# Stored confidence — computed from validator outcomes, not the model's number
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("soft_failures", "model_confidence", "is_paid_receipt", "expected"),
    [
        ((), 0.9, False, "high"),
        ((), 0.7, False, "high"),  # floor is inclusive
        ((), 0.69, False, "low"),  # model unsure → review
        ((), None, False, "low"),  # model gave no number
        (("no_due_date",), 0.95, False, "low"),
        (("amount_not_in_text",), 0.95, False, "low"),
        ((), 0.99, True, "low"),  # paid receipt is never high
    ],
)
def test_confidence_table(
    soft_failures: tuple[str, ...],
    model_confidence: float | None,
    is_paid_receipt: bool,
    expected: str,
) -> None:
    band = compute_confidence(
        soft_failures,
        model_confidence=model_confidence,
        is_paid_receipt=is_paid_receipt,
        model_floor=0.7,
    )
    assert band == expected


# ---------------------------------------------------------------------------
# validate_bill — the composed report
# ---------------------------------------------------------------------------


def _report(**overrides) -> ValidationReport:
    fields = {
        "evidence": "Amount due: $184.20\nDue date: 17 December 2026",
        "amount": Decimal("184.20"),
        "due_date": date(2026, 12, 17),
        "is_paid_receipt": False,
        "model_confidence": 0.9,
        "text": BODY,
        "sender": "billing@southbankenergy.example.com.au",
        "received_at": RECEIVED,
        "model_floor": 0.7,
    }
    fields.update(overrides)
    return validate_bill(**fields)


def test_clean_bill_is_high_and_not_rejected() -> None:
    report = _report()
    assert not report.rejected
    assert report.reasons == ()
    assert report.confidence == "high"
    assert report.due_date == date(2026, 12, 17)


def test_evidence_not_in_text_rejects() -> None:
    report = _report(evidence="totally invented sentence")
    assert report.rejected
    assert "evidence_not_in_text" in report.reasons


def test_missing_due_date_is_low() -> None:
    report = _report(due_date=None)
    assert not report.rejected
    assert report.confidence == "low"
    assert "no_due_date" in report.reasons


def test_due_date_not_in_text_is_low() -> None:
    report = _report(due_date=date(2026, 12, 18))
    assert report.confidence == "low"
    assert "due_date_not_in_text" in report.reasons


def test_ambiguous_numeric_date_au_sender_stays_high() -> None:
    text = "Invoice 2211\nAmount: $120.00\nDue: 03/04/2027"
    report = _report(
        text=text,
        evidence="Amount: $120.00\nDue: 03/04/2027",
        amount=Decimal("120.00"),
        due_date=date(2027, 4, 3),
    )
    assert report.confidence == "high"
    assert report.due_date == date(2027, 4, 3)


def test_ambiguous_numeric_date_non_au_sender_is_low() -> None:
    text = "Amount due: $450.00\nPayment due: 01/02/2027"
    report = _report(
        text=text,
        evidence="Amount due: $450.00\nPayment due: 01/02/2027",
        amount=Decimal("450.00"),
        due_date=date(2027, 2, 1),
        sender="invoices@pixelforge.example",
    )
    assert report.confidence == "low"
    assert "ambiguous_date_order" in report.reasons
    assert report.due_date == date(2027, 2, 1)


def test_month_first_reading_of_ambiguous_date_is_corrected_to_day_first() -> None:
    """AU default is DMY: if the model chose MDY, store the DMY reading, low."""
    text = "Amount due: $450.00\nPayment due: 01/02/2027"
    report = _report(
        text=text,
        evidence="Amount due: $450.00\nPayment due: 01/02/2027",
        amount=Decimal("450.00"),
        due_date=date(2027, 1, 2),
        sender="invoices@pixelforge.example",
    )
    assert report.due_date == date(2027, 2, 1)
    assert report.confidence == "low"
    assert "date_order_corrected" in report.reasons


def test_due_date_out_of_window_is_low() -> None:
    text = "Amount due: $143.75\nDue date: 2099-01-01"
    report = _report(
        text=text,
        evidence="Amount due: $143.75",
        amount=Decimal("143.75"),
        due_date=date(2099, 1, 1),
    )
    assert report.confidence == "low"
    assert "due_date_out_of_window" in report.reasons


def test_paid_receipt_is_never_high() -> None:
    report = _report(is_paid_receipt=True, due_date=None)
    assert report.confidence == "low"
    assert "paid_receipt" in report.reasons
