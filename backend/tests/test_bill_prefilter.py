"""Unit tests for the deterministic bill pre-filter (#75).

``app.services.bill_prefilter.prefilter`` is a pure function: an
:class:`EmailMessageInput` in, a :class:`PrefilterResult` out, no I/O. These
tests pin the rule from docs/proactive-assistant.md §3 — *currency amount*
AND (*due-date cue* OR *sender/subject hint*) — plus the recall-driven
extensions the module documents (``£``/``€``/``NZ$``, ISO codes, ``payable``,
``debited``, insurance/strata/rates vocabulary). The golden-set sweep lives
in ``tests/eval/test_prefilter_fast.py``.
"""

import pytest

from app.services.bill_prefilter import (
    EmailMessageInput,
    PrefilterResult,
    prefilter,
)
from tests.eval.extraction_golden_set import strip_html


def _msg(
    body: str,
    *,
    sender: str = "someone@example.com",
    subject: str = "Hello",
    label_ids: list[str] | None = None,
) -> EmailMessageInput:
    """Build an input with neutral sender/subject so only ``body`` matters."""
    return EmailMessageInput(
        sender=sender, subject=subject, body=body, label_ids=label_ids or []
    )


# ---------------------------------------------------------------------------
# Amount patterns
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "Total due: $59.00",
        "Amount payable: A$312.55 by Friday",
        "Amount: AU$1,043.60 due soon",
        "Amount due: AUD 29.00",
        "Total: $48.00 USD, please pay by Monday",
        "Betrag: 15.99 EUR\nFällig am: 2026-12-21",
        "Amount: £120.00\nPlease pay by 10 January",
        "Betrag: €15.99 fällig",
        "Your fee is NZ$75.50, due 7 December",
        "Closing balance: $2,318.44\nPayment due date: 24 December",
        "Balance $1,250,000.00 due",
        "$10 due Friday",
    ],
)
def test_amount_patterns_are_recognised(body: str) -> None:
    result = prefilter(_msg(body))
    assert result.is_candidate, result
    assert any(cue.startswith("amount:") for cue in result.matched_cues), result


@pytest.mark.parametrize(
    "body",
    [
        "Your payment is due on Friday",  # due cue but no amount
        "Invoice INV-2026-0092 attached, due 1 Jan",  # digits but no currency
        "Room 404 is due for cleaning",  # bare number
    ],
)
def test_no_amount_means_not_a_candidate(body: str) -> None:
    result = prefilter(_msg(body))
    assert not result.is_candidate, result
    assert not any(cue.startswith("amount:") for cue in result.matched_cues)


# ---------------------------------------------------------------------------
# Due-date cues (body or subject) — any one, with an amount, is enough
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "$59.00 due 15 Dec 2026",
        "$59.00 — Due date: 18 December 2026",
        "Payment due: $59.00",
        "$59.00 — pay by 15 Dec",
        "Please Pay By 15 Dec: $59.00",
        "Amount payable: $312.55 by 5 January",
        "$89.99 will be direct debited on 20 December",
        "Direct debit on 20 December: $89.99",
        "$86.15 will be debited from your card",
        "Your payment of $212.10 is now overdue",
        "FINAL NOTICE: $184.20 remains unpaid",
        "Betrag: 15.99 EUR\nFällig am: 2026-12-21",
    ],
)
def test_due_cues_with_amount_are_candidates(body: str) -> None:
    result = prefilter(_msg(body))
    assert result.is_candidate, result
    assert any(cue.startswith("due:") for cue in result.matched_cues), result


def test_due_cue_matching_is_case_insensitive_and_word_bounded() -> None:
    assert prefilter(_msg("TOTAL DUE: $59.00")).is_candidate
    # "residue" / "undue" must not count as the word "due".
    result = prefilter(_msg("Residue of $59.00 left in the account"))
    assert not any(cue.startswith("due:") for cue in result.matched_cues)


def test_due_cue_in_subject_counts() -> None:
    result = prefilter(_msg("Amount: $59.00", subject="Payment due 15 Dec"))
    assert result.is_candidate
    assert "due:due" in result.matched_cues


# ---------------------------------------------------------------------------
# Sender / subject hints — the other way in, for emails with no due wording
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sender", "subject"),
    [
        ("billing@southbankenergy.example.com.au", "Thanks for your payment"),
        ("accounts@fernleafphysio.example.com.au", "Hello"),
        ("invoices@pixelforge.example", "Hello"),
        ("statements@wattlebank.example.com.au", "Hello"),
        ("rates@cityofwestharbour.example", "Hello"),
        ("levies@northpointstrata.example.com.au", "Hello"),
        ("renewals@kookaburra-insure.example.com.au", "Hello"),
        ("collections@southbankenergy.example.com.au", "Hello"),
        ("rechnung@alpenhost.example", "Hello"),
        ("someone@example.com", "Invoice 2211 — Fernleaf Physio"),
        ("someone@example.com", "Your bill is ready"),
        ("someone@example.com", "Your credit card statement is ready"),
        ("someone@example.com", "Quarterly account now available"),
        ("someone@example.com", "Levy notice — Lot 14"),
        ("someone@example.com", "Rates instalment 3 of 4"),
        ("someone@example.com", "Upcoming monthly premium"),
        ("someone@example.com", "Your car insurance renewal"),
        ("someone@example.com", "Alpenhost Rechnung 2026-12"),
    ],
)
def test_sender_or_subject_hint_with_amount_is_a_candidate(
    sender: str, subject: str
) -> None:
    result = prefilter(
        _msg("Charged: $15.99 to your card", sender=sender, subject=subject)
    )
    assert result.is_candidate, result
    assert any(cue.startswith(("sender:", "subject:")) for cue in result.matched_cues)


def test_hint_in_body_alone_is_not_enough() -> None:
    """§3 scopes hints to sender/subject; body vocabulary is too common."""
    result = prefilter(_msg("Your account was charged $15.99. Invoice attached."))
    assert not result.is_candidate, result


def test_amount_alone_is_not_enough() -> None:
    result = prefilter(_msg("Headphones now $99 (was $199). Offer ends Friday."))
    assert not result.is_candidate
    assert result.matched_cues == ["amount:$99"]


# ---------------------------------------------------------------------------
# Gmail labels: promotions lower priority but never exclude
# ---------------------------------------------------------------------------


def test_category_promotions_lowers_priority_but_keeps_candidate() -> None:
    result = prefilter(
        _msg("Total due: $59.00", label_ids=["INBOX", "CATEGORY_PROMOTIONS"])
    )
    assert result.is_candidate
    assert result.low_priority
    assert "label:CATEGORY_PROMOTIONS" in result.matched_cues


def test_other_labels_do_not_lower_priority() -> None:
    result = prefilter(_msg("Total due: $59.00", label_ids=["INBOX", "IMPORTANT"]))
    assert result.is_candidate
    assert not result.low_priority


def test_label_ids_default_to_empty() -> None:
    message = EmailMessageInput(sender="a@example.com", subject="x", body="y")
    assert message.label_ids == []
    assert not prefilter(message).low_priority


# ---------------------------------------------------------------------------
# HTML-only bodies: the caller strips tags; the rule then applies unchanged
# ---------------------------------------------------------------------------


def test_html_only_body_after_strip_html() -> None:
    html = (
        "<div><p>Invoice INV-7742</p><p>Total: <span>$79.00</span></p>"
        "<p>Payment due <span>14 December 2026</span></p></div>"
    )
    result = prefilter(_msg(strip_html(html)))
    assert result.is_candidate
    assert "amount:$79.00" in result.matched_cues


def test_raw_html_body_still_matches_when_caller_forgot_to_strip() -> None:
    """Tags sit between tokens, so the regexes survive un-stripped HTML."""
    html = "<p><strong>Amount due: $97.40</strong><br>Due date: 22 December</p>"
    assert prefilter(_msg(html)).is_candidate


# ---------------------------------------------------------------------------
# Negatives and the result shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "",
        "This week: running 14B models on a laptop. Read online · Unsubscribe",
        "Get 100GB for $69.00/month. Offer available until 31 December.",
        "Meeting moved to 3pm, room 12.",
    ],
)
def test_plain_non_bills_are_rejected(body: str) -> None:
    assert not prefilter(_msg(body)).is_candidate


def test_result_is_a_pydantic_model_with_cues() -> None:
    result = prefilter(_msg("Total due: $59.00"))
    assert isinstance(result, PrefilterResult)
    assert result.model_dump() == {
        "is_candidate": True,
        "low_priority": False,
        "matched_cues": ["amount:$59.00", "due:due"],
    }


def test_matched_cues_are_deduplicated_and_ordered() -> None:
    result = prefilter(_msg("$59.00 is due. Yes, due. Pay by Friday. $59.00."))
    assert result.matched_cues == ["amount:$59.00", "due:due", "due:pay by"]


def test_prefilter_is_pure() -> None:
    message = _msg("Total due: $59.00", label_ids=["CATEGORY_PROMOTIONS"])
    first = prefilter(message)
    second = prefilter(message)
    assert first == second
    assert message.label_ids == ["CATEGORY_PROMOTIONS"]
