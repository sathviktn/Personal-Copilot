"""Keyword matching for golden-set answers, by fact rather than by spelling (#235).

The answer tier checks that a grounded answer contains one of the case's
keywords. A plain substring match failed correct answers worded differently
from the keyword: "1 hour and 8 minutes and 30 seconds" against "1:08". Adding
the spelling a model happened to use, after seeing it, would tune the set to
one run, so instead both the answer and the keyword are rewritten to one
canonical form for the three kinds of fact the set checks:

* **durations** become a clock: "1 hour and 8 minutes" and "68 minutes" are
  both ``1:08``; seconds are kept (``1:08:30``);
* **dates** become day-first with no ordinal: "March 14, 2027", "the 14th of
  March" and "14 Mar" are all ``14 march``;
* **amounts** lose thousands separators and a zero cents part: "$2,150.00" is
  ``$2150``.

A keyword that starts or ends with a digit must not touch another digit, so
"2150" never matches inside "21500" and "4 march" never inside "14 march".
Other keywords stay plain case-insensitive substrings, as before.

Only the answer tier uses this. The retrieval tier's "chunk holds the answer"
check reads the fixed corpus, whose wording the keywords were written from.
"""

import re
import unicodedata

_MONTHS = (
    "january february march april may june july august september october "
    "november december"
).split()
_MONTH = "(" + "|".join(_MONTHS) + ")"
# "Sept" and the three-letter forms, mapped to the full name first.
_ABBREVIATIONS = {month[:3]: month for month in _MONTHS} | {"sept": "september"}
_ABBREVIATION = re.compile(r"\b(" + "|".join(_ABBREVIATIONS) + r")\b\.?")

_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_ZERO_CENTS = re.compile(r"(?<=\d)\.00\b")
_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b")
_DAY_OF_MONTH = re.compile(r"\b(\d{1,2}) of " + _MONTH + r"\b")
_MONTH_FIRST = re.compile(r"\b" + _MONTH + r" (\d{1,2})\b(?![:\d])")

_JOIN = r"\s*,?\s*(?:and\s+)?"  # "1 hour, and 8 minutes"
_HOURS = re.compile(
    r"\b(\d+)\s*(?:hours?|hrs?|h)\b"
    + r"(?:"
    + _JOIN
    + r"(\d+)(?:\s*(?:minutes?|mins?|m)\b)?)?"  # "1 hour 8": minutes implied
    + r"(?:"
    + _JOIN
    + r"(\d+)\s*(?:seconds?|secs?|s)\b)?"
)
_MINUTES = re.compile(
    r"\b(\d+)\s*(?:minutes?|mins?)\b(?:" + _JOIN + r"(\d+)\s*(?:seconds?|secs?)\b)?"
)


def _clock(hours: int, minutes: int, seconds: str | None) -> str:
    """``h:mm`` or ``h:mm:ss``, carrying whole hours out of the minutes."""
    hours, minutes = hours + minutes // 60, minutes % 60
    clock = f"{hours}:{minutes:02d}"
    return f"{clock}:{int(seconds):02d}" if seconds else clock


def _hours_to_clock(match: re.Match[str]) -> str:
    return _clock(int(match[1]), int(match[2] or 0), match[3])


def _minutes_to_clock(match: re.Match[str]) -> str:
    return _clock(0, int(match[1]), match[2])


def normalise(text: str) -> str:
    """Rewrite durations, dates and amounts in ``text`` to one canonical form.

    Also lowercases, folds Unicode compatibility forms (a non-breaking space
    becomes a space) and collapses whitespace. Idempotent.
    """
    text = unicodedata.normalize("NFKC", text).lower()
    text = _ABBREVIATION.sub(lambda m: _ABBREVIATIONS[m[1]], text)
    text = _ZERO_CENTS.sub("", _THOUSANDS.sub("", text))
    text = _ORDINAL.sub(r"\1", text)
    text = _DAY_OF_MONTH.sub(r"\1 \2", text)
    text = _MONTH_FIRST.sub(r"\2 \1", text)
    text = _MINUTES.sub(_minutes_to_clock, _HOURS.sub(_hours_to_clock, text))
    return " ".join(text.split())


def contains_keyword(answer: str, keyword: str) -> bool:
    """True when ``answer`` states the fact ``keyword`` names.

    Both sides are :func:`normalise`-d. A keyword edge that is a digit may not
    sit next to another digit (or a decimal part) in the answer.
    """
    target = normalise(keyword)
    left = r"(?<![\d.,:])" if target[:1].isdigit() else ""
    right = r"(?![\d]|[.,]\d)" if target[-1:].isdigit() else ""
    return re.search(left + re.escape(target) + right, normalise(answer)) is not None
