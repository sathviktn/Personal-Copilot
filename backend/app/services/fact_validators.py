"""Deterministic validators for LLM-extracted bill facts (#76, ADR-009 §4).

The local model's output is *untrusted*: it may hallucinate an amount, pick
the statement date instead of the due date, read a numeric date month-first,
or be steered by text inside the email. Every function here is pure — no
LLM, no database, no settings — and together they decide the **stored**
confidence band, which is what schedules a reminder. The model's own
``model_confidence`` is only one input, never the decider.

The rules, from docs/proactive-assistant.md §4:

1. ``evidence`` must be a verbatim substring of the email text (modulo
   whitespace). Failing this is a **hard** reject: a quote that isn't in
   the email is a hallucination and nothing else about the fact can be
   trusted.
2. The amount string must appear in the text — soft.
3. The due date must re-parse from a date in the text. Numeric dates are
   read **day-first** (Australian default); when the month-first reading
   is also a valid, different date and the sender is not clearly
   Australian, confidence drops to ``low``. If the model chose the
   month-first reading, the stored date is corrected to day-first (still
   ``low``, so the user reviews it).
4. ``due_date`` must lie within 30 days before and 365 days after
   ``received_at`` — soft. This is what defeats "due 2099-01-01" injections.
5. A paid receipt is stored but never ``high``, so it never becomes a
   reminder.

Band: ``high`` only when no soft check failed, the model's number is at or
above the floor, and it isn't a receipt; otherwise ``low`` (needs review).
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final, Literal

Confidence = Literal["high", "low"]

# Validator 4 window. Overdue/final notices arrive after the due date, so a
# month of slack backwards; a year forwards covers annual renewals.
MAX_DAYS_PAST: Final = 30
MAX_DAYS_AHEAD: Final = 365

# Australian country-code TLDs: ``.com.au``, ``.gov.au``, bare ``.au`` …
_AU_DOMAIN: Final = re.compile(r"\.au$", re.IGNORECASE)

_MONTHS: Final = {
    name: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may", "may"),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for name in names
}
_MONTH_RE: Final = "|".join(sorted(_MONTHS, key=len, reverse=True))

# "17 December 2026", "5th Dec 2026"
_DAY_MONTH_YEAR: Final = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_RE})\.?,?\s+(\d{{4}})\b", re.I
)
# "December 17, 2026", "Dec 5 2026"
_MONTH_DAY_YEAR: Final = re.compile(
    rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I
)
# "2026-12-17"
_ISO: Final = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
# "03/04/2027", "3.4.2027", "03-04-2027"
_NUMERIC: Final = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")

_WS: Final = re.compile(r"\s+")


@dataclass(frozen=True)
class DateCandidate:
    """One date-looking string in the email and its possible readings.

    ``day_first`` / ``month_first`` are the two readings of a numeric date;
    for textual and ISO dates they are equal. ``ambiguous`` is true only
    when both readings are valid *and* differ (``03/04/2027``), which is
    the case validator 3 escalates.
    """

    text: str
    day_first: date | None
    month_first: date | None

    @property
    def ambiguous(self) -> bool:
        return (
            self.day_first is not None
            and self.month_first is not None
            and self.day_first != self.month_first
        )


@dataclass(frozen=True)
class ValidationReport:
    """Outcome of :func:`validate_bill`.

    ``rejected`` means a hard validator failed and the fact must be
    discarded. ``reasons`` lists every failed check by code (also the soft
    ones that only lowered confidence). ``due_date`` is the date to store —
    the model's, or the day-first correction (``date_order_corrected``).
    """

    rejected: bool
    reasons: tuple[str, ...]
    due_date: date | None
    confidence: Confidence


def _collapse_ws(text: str) -> str:
    """Fold any whitespace run to one space so newline/space drift is ignored."""
    return _WS.sub(" ", text).strip()


def evidence_in_text(evidence: str, text: str) -> bool:
    """Validator 1: ``evidence`` occurs verbatim in ``text`` (whitespace-folded)."""
    needle = _collapse_ws(evidence)
    return bool(needle) and needle in _collapse_ws(text)


def amount_in_text(amount: Decimal, text: str) -> bool:
    """Validator 2: the amount appears as ``1,250.00``, ``1250.00`` or ``1250``."""
    forms = {f"{amount:,.2f}", f"{amount:.2f}"}
    if amount == amount.to_integral_value():
        forms.add(f"{amount:.0f}")
    return any(form in text for form in forms)


def _safe_date(year: int, month: int, day: int) -> date | None:
    """``date(...)`` or ``None`` when the triple isn't a real calendar date."""
    try:
        return date(year, month, day)
    except ValueError:
        return None


def date_candidates(text: str) -> list[DateCandidate]:
    """Every date-looking string in ``text`` with its day-first/month-first readings.

    Textual months and ISO dates have one reading. Numeric ``a/b/yyyy``
    gets both; either may be ``None`` when that order isn't a valid date
    (``12/15/2026`` is only valid month-first).
    """
    found: list[DateCandidate] = []
    for m in _DAY_MONTH_YEAR.finditer(text):
        d = _safe_date(int(m[3]), _MONTHS[m[2].lower()], int(m[1]))
        found.append(DateCandidate(m[0], d, d))
    for m in _MONTH_DAY_YEAR.finditer(text):
        d = _safe_date(int(m[3]), _MONTHS[m[1].lower()], int(m[2]))
        found.append(DateCandidate(m[0], d, d))
    for m in _ISO.finditer(text):
        d = _safe_date(int(m[1]), int(m[2]), int(m[3]))
        found.append(DateCandidate(m[0], d, d))
    for m in _NUMERIC.finditer(text):
        a, b, year = int(m[1]), int(m[2]), int(m[3])
        dmy, mdy = _safe_date(year, b, a), _safe_date(year, a, b)
        # Only one valid order → that's the date, not an ambiguity.
        found.append(DateCandidate(m[0], dmy or mdy, mdy or dmy))
    return [c for c in found if c.day_first or c.month_first]


def is_au_sender(sender: str) -> bool:
    """True when the sender's domain ends in ``.au`` (``.com.au``, ``.gov.au`` …)."""
    domain = sender.rsplit("@", 1)[-1].strip().rstrip(">")
    return bool(_AU_DOMAIN.search(domain))


def due_date_in_window(due: date, received_at: datetime) -> bool:
    """Validator 4: not more than 30 days past nor 365 days ahead of receipt."""
    anchor = received_at.date()
    return (
        anchor - timedelta(days=MAX_DAYS_PAST)
        <= due
        <= anchor + timedelta(days=MAX_DAYS_AHEAD)
    )


def compute_confidence(
    soft_failures: tuple[str, ...] | list[str],
    *,
    model_confidence: float | None,
    is_paid_receipt: bool,
    model_floor: float,
) -> Confidence:
    """The stored band: ``high`` only when nothing is in doubt.

    Args:
        soft_failures: Codes of soft validators that failed (empty = clean).
        model_confidence: The model's advisory 0..1 number, or ``None``.
        is_paid_receipt: Receipts are facts but never reminders → ``low``.
        model_floor: Minimum advisory confidence for ``high`` (settings).
    """
    if soft_failures or is_paid_receipt:
        return "low"
    if model_confidence is None or model_confidence < model_floor:
        return "low"
    return "high"


def _check_due_date(due_date: date, text: str, sender: str) -> tuple[date, list[str]]:
    """Validator 3: re-parse ``due_date`` from ``text`` day-first.

    Returns the date to store and the soft-failure codes. A month-first
    reading of an ambiguous numeric date is corrected to day-first.
    """
    candidates = date_candidates(text)
    day_first_hits = [c for c in candidates if c.day_first == due_date]
    if day_first_hits:
        if any(c.ambiguous for c in day_first_hits) and not is_au_sender(sender):
            return due_date, ["ambiguous_date_order"]
        return due_date, []
    month_first_hits = [
        c for c in candidates if c.ambiguous and c.month_first == due_date
    ]
    if month_first_hits and month_first_hits[0].day_first is not None:
        return month_first_hits[0].day_first, ["date_order_corrected"]
    return due_date, ["due_date_not_in_text"]


def _date_checks(
    due_date: date | None, text: str, sender: str, received_at: datetime
) -> tuple[date | None, list[str]]:
    """Validators 3 and 4 together: re-parse, correct, then window-check."""
    if due_date is None:
        return None, ["no_due_date"]
    stored_due, reasons = _check_due_date(due_date, text, sender)
    if not due_date_in_window(stored_due, received_at):
        reasons.append("due_date_out_of_window")
    return stored_due, reasons


def validate_bill(
    *,
    evidence: str,
    amount: Decimal,
    due_date: date | None,
    is_paid_receipt: bool,
    model_confidence: float | None,
    text: str,
    sender: str,
    received_at: datetime,
    model_floor: float,
) -> ValidationReport:
    """Run validators 1–5 over one extracted bill and compute its band.

    Args:
        evidence, amount, due_date, is_paid_receipt, model_confidence: The
            model's fields, as parsed from its JSON.
        text: Subject + body the model saw (what quotes are checked against).
        sender: From header, for the AU day-first rule.
        received_at: Anchor for the due-date window.
        model_floor: Settings value below which ``high`` is withheld.
    """
    if not evidence_in_text(evidence, text):
        return ValidationReport(True, ("evidence_not_in_text",), due_date, "low")

    reasons = [] if amount_in_text(amount, text) else ["amount_not_in_text"]
    stored_due, date_reasons = _date_checks(due_date, text, sender, received_at)
    reasons.extend(date_reasons)
    if is_paid_receipt:
        reasons.append("paid_receipt")

    band = compute_confidence(
        reasons,
        model_confidence=model_confidence,
        is_paid_receipt=is_paid_receipt,
        model_floor=model_floor,
    )
    return ValidationReport(False, tuple(reasons), stored_due, band)
