"""Keyword checks accept equivalent wordings of one fact (#235).

The golden set's keyword check is a substring match, so a correct answer
written "1 hour and 8 minutes and 30 seconds" failed a case whose keywords are
"1:08", "68 minutes" and "1 hour 8". The fix is a small normaliser applied to
both the answer and the keyword, by rule, for the three kinds of fact the set
checks (durations, dates, amounts), never by adding strings after seeing an
answer. These tests pin each rule and that a wrong fact still fails.
"""

import pytest

from tests.eval.answer_keywords import contains_keyword, normalise


@pytest.mark.parametrize(
    ("answer", "keyword"),
    [
        # durations: words, clock form and total minutes are one fact
        ("It took 1 hour and 8 minutes and 30 seconds.", "1:08"),
        ("It took 1 hour and 8 minutes and 30 seconds.", "68 minutes"),
        ("It took 1 hour and 8 minutes and 30 seconds.", "1 hour 8"),
        ("It took 1 hr, 8 mins.", "1:08"),
        ("It took 1:08:30.", "1:08"),
        ("It took 68 minutes.", "1:08"),
        # dates: ordinals, "of", and month-first order
        ("It renews on March 14, 2027.", "14 March"),
        ("It renews on the 14th of March.", "14 March"),
        ("Departs April 3rd.", "3 April"),
        # amounts: thousands separators and currency formatting
        ("The total is $2,150.00.", "2150"),
        ("The total is 2150 dollars.", "2,150"),
        ("Premium: AUD 912 a year.", "912"),
        # plain text still matches, case-insensitively, across odd spaces
        ("Network name: Bluegum-Mesh", "bluegum-mesh"),
    ],
)
def test_equivalent_wordings_match(answer: str, keyword: str) -> None:
    assert contains_keyword(answer, keyword)


@pytest.mark.parametrize(
    ("answer", "keyword"),
    [
        ("It took 1 hour and 18 minutes.", "1:08"),  # a different duration
        ("It took 58 minutes.", "68 minutes"),
        ("It renews on 4 March.", "14 March"),  # no partial day match
        ("It renews on 14 May.", "14 March"),
        ("The total is $21,500.", "2150"),  # no partial amount match
        ("The total is 2,150.", "215"),
        ("Hourly rate", "1 hour"),
    ],
)
def test_different_facts_do_not_match(answer: str, keyword: str) -> None:
    assert not contains_keyword(answer, keyword)


def test_normalise_is_idempotent() -> None:
    text = "Took 1 hour and 8 minutes on April 3rd for $2,150."
    assert normalise(normalise(text)) == normalise(text)
