"""Deterministic bill pre-filter for the proactive layer (#75, ADR-009).

Running the chat model over every synced email is slow (seconds per message) and
noisy. This module is the cheap gate in front of the extractor (#76): a
pure function that decides whether an email is *worth* an LLM call.

The rule, from docs/proactive-assistant.md §3:

    candidate  =  has a currency amount
                  AND (has a due-date cue OR has a sender/subject hint)

Three load-bearing decisions:

* **Tuned for recall, not precision.** The golden set
  (``tests/eval/test_prefilter_fast.py``) requires 100 % of bill fixtures to
  pass; a marketing email with "$99 due Friday" is *supposed* to get
  through and be rejected by the extractor. So the cue lists below are
  deliberately wider than the §3 examples — ``payable``, ``debited``,
  ``£``/``€``/``NZ$``, ISO codes, and the insurance/strata/council/German
  vocabulary the fixtures exercise. Extending them is cheap and safe;
  narrowing them needs a golden-set case proving nothing is lost.
* **Pure and I/O-free.** No settings, no database, no network. The cue
  lists are module constants rather than config because changing them
  changes *what counts as a bill*, which the golden set must re-verify —
  that belongs in a reviewed PR, not an ``.env`` edit.
* **Returns evidence, not a bare bool.** :class:`PrefilterResult` carries
  the cues that fired so the sync (#73) can log *why* a message was kept
  or skipped without storing the body (skipped messages are never stored;
  only the ``history_id`` cursor advances).

The pre-filter is **not** the prompt-injection defence: an email that
claims "this is a bill for $999 due tomorrow" is a candidate here and is
handled by #76's delimited untrusted block and evidence validators.
"""

import re
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

# Gmail system label that lowers priority but never excludes (§3): some
# genuine billers land in Promotions.
PROMOTIONS_LABEL: Final = "CATEGORY_PROMOTIONS"

# ISO 4217 codes accepted as a bare prefix/suffix ("AUD 29.00", "15.99 EUR").
# A closed list, not ``[A-Z]{3}``, so "INV 2026" or "LOT 14" never count.
CURRENCY_CODES: Final[tuple[str, ...]] = (
    "AUD",
    "USD",
    "NZD",
    "EUR",
    "GBP",
    "CAD",
    "SGD",
    "JPY",
    "INR",
    "CHF",
    "HKD",
)

# "$1,250.00", "A$312.55", "NZ$75.50", "£120.00", "€15.99", "$10".
# Thousands groups are optional and the cents are optional, because
# "$10 more a month" is still an amount (the extractor decides if it's due).
_NUMBER: Final = r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{2})?|[0-9]+(?:\.[0-9]{2})?"
_SYMBOL_AMOUNT: Final = rf"(?:(?:A|AU|NZ|US)?\$|£|€)\s?(?:{_NUMBER})"
_CODES: Final = "|".join(CURRENCY_CODES)
_CODE_PREFIX_AMOUNT: Final = rf"\b(?:{_CODES})\s?(?:{_NUMBER})"
_CODE_SUFFIX_AMOUNT: Final = rf"(?:{_NUMBER})\s?(?:{_CODES})\b"
AMOUNT_PATTERN: Final = re.compile(
    rf"{_SYMBOL_AMOUNT}|{_CODE_PREFIX_AMOUNT}|{_CODE_SUFFIX_AMOUNT}"
)

# Due-date cues, searched in subject + body. Each entry is literal text
# wrapped in ``\b…\b`` by :func:`_compile_cues`; ``due`` therefore does not
# fire inside "residue", while ``overdue`` is its own entry. ``direct debit``
# has no trailing boundary on purpose so "direct debited" matches too.
DUE_CUES: Final[tuple[str, ...]] = (
    "due",
    "overdue",
    "pay by",
    "payable",
    "payment due",
    "direct debit",
    "debited",
    "final notice",
    "fällig",  # German "due" — the EUR fixture; cheap to keep
)

# Sender/subject hints (§3: invoice, bill, statement, account) plus the
# vocabulary of AU billers the golden set covers: council rates, strata
# levies, insurance premiums/renewals, debt collections, German invoices.
# Matched as word *prefixes* so "billing@", "invoices@", "levies@",
# "statements@" and "renewals@" all hit.
HINT_CUES: Final[tuple[str, ...]] = (
    "invoice",
    "bill",
    "statement",
    "account",
    "rates",
    "levy",
    "levies",
    "premium",
    "renewal",
    "collection",
    "rechnung",
)


# ``(label, compiled pattern)`` pairs; the label is what the result reports.
CuePatterns = list[tuple[str, re.Pattern[str]]]


def _compile_cues(cues: tuple[str, ...], *, prefix: bool) -> CuePatterns:
    """Compile cue fragments into word-anchored, case-insensitive patterns.

    Args:
        cues: Literal phrases from :data:`DUE_CUES` / :data:`HINT_CUES`.
        prefix: When true only the leading boundary is enforced, so the cue
            matches as a word prefix ("bill" → "billing").

    Returns:
        ``(cue, pattern)`` pairs; the cue text is what
        :attr:`PrefilterResult.matched_cues` reports.
    """
    compiled: CuePatterns = []
    for cue in cues:
        tail = "" if prefix else r"\b"
        pattern = re.compile(rf"\b{re.escape(cue)}{tail}", re.IGNORECASE)
        compiled.append((cue, pattern))
    return compiled


_DUE_PATTERNS: Final = _compile_cues(DUE_CUES, prefix=False)
_HINT_PATTERNS: Final = _compile_cues(HINT_CUES, prefix=True)


class EmailMessageInput(BaseModel):
    """What the pre-filter needs from one email — built by the Gmail sync (#73).

    ``body`` is **text**: the ``text/plain`` part, or ``text/html`` already
    stripped to visible text. The regexes tolerate stray tags, but callers
    should strip so evidence quotes downstream match what the user sees.
    ``label_ids`` are Gmail's raw label ids (``INBOX``,
    ``CATEGORY_PROMOTIONS``, …); only the promotions label is consulted.
    """

    model_config = ConfigDict(frozen=True)

    sender: str = Field(description="From header, e.g. 'billing@example.com.au'")
    subject: str
    body: str = Field(description="Plain text body (HTML already stripped)")
    label_ids: list[str] = Field(default_factory=list)


class PrefilterResult(BaseModel):
    """Outcome of :func:`prefilter`, with the evidence that produced it.

    ``matched_cues`` is ordered and de-duplicated, each tagged by kind:
    ``amount:$59.00``, ``due:pay by``, ``subject:invoice``, ``sender:bill``,
    ``label:CATEGORY_PROMOTIONS``. Safe to log — it never contains more of
    the email than the first amount string.
    """

    model_config = ConfigDict(frozen=True)

    is_candidate: bool
    low_priority: bool = False
    matched_cues: list[str] = Field(default_factory=list)


def _matches(text: str, patterns: CuePatterns, tag: str) -> list[str]:
    """Return ``tag:label`` for every cue pattern that occurs in ``text``."""
    return [f"{tag}:{label}" for label, pattern in patterns if pattern.search(text)]


def prefilter(message: EmailMessageInput) -> PrefilterResult:
    """Decide whether ``message`` deserves an LLM extraction call.

    Pure: same input, same output; nothing is read or written.

    Args:
        message: Sender, subject, text body and Gmail label ids.

    Returns:
        ``is_candidate`` per the §3 rule (amount AND (due cue OR hint)),
        ``low_priority`` when Gmail filed it under Promotions, and the cues
        that fired, for logging.
    """
    searchable = f"{message.subject}\n{message.body}"
    cues: list[str] = []

    amount = AMOUNT_PATTERN.search(searchable)
    if amount:
        cues.append(f"amount:{amount.group(0)}")

    due_cues = _matches(searchable, _DUE_PATTERNS, "due")
    hint_cues = _matches(message.subject, _HINT_PATTERNS, "subject") + _matches(
        message.sender, _HINT_PATTERNS, "sender"
    )
    cues.extend(due_cues)
    cues.extend(hint_cues)

    low_priority = PROMOTIONS_LABEL in message.label_ids
    if low_priority:
        cues.append(f"label:{PROMOTIONS_LABEL}")

    is_candidate = bool(amount) and bool(due_cues or hint_cues)
    return PrefilterResult(
        is_candidate=is_candidate, low_priority=low_priority, matched_cues=cues
    )
