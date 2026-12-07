"""Cheap consistency checks on the public docs (#257).

The repository goes public at 1.0, so the README and ``CLAUDE.md`` are part
of the product. Most of their prose cannot be asserted, but a few things can,
and each one below was found wrong in the pre-1.0 review:

* Test counts drifted: the README said "860+" while the suite had grown past
  1,400. Now the project tree in ``CLAUDE.md`` (its ``←`` lines) is the one
  place that states the current counts, and every count the README states
  must match it. Release notes in "Current Status" keep their own
  at-release counts; those are history, not current figures.
* The README promised "No hallucinations. No cloud." Neither holds as a
  guarantee (a hostile document can still steer an answer, #252; the MCP
  server and the Google integrations send data out when enabled), so the
  absolute wording must not come back.
* The README's short performance table is a copy of rows from the full table
  in ``docs/evaluation.md``; a row edited in one place only fails here.
* ``CLAUDE.md`` carried a "Historical Phase 1 checklists" block that the file
  itself called stale; CHANGELOG and git history keep that record.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "README.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"
EVALUATION = REPO_ROOT / "docs" / "evaluation.md"

# "1,627 backend tests", "571 Vitest tests", "20 Playwright tests".
COUNT_KINDS = {
    "backend": re.compile(r"(\d[\d,]*) backend tests"),
    "vitest": re.compile(r"(\d[\d,]*) Vitest tests"),
    "playwright": re.compile(r"(\d[\d,]*) Playwright tests"),
}


def _counts(text: str, kind: str) -> set[str]:
    """Every count of one kind that ``text`` states, as written."""
    return set(COUNT_KINDS[kind].findall(text))


def _tree_counts(kind: str) -> set[str]:
    """Counts of one kind stated in ``CLAUDE.md``'s project tree."""
    tree = "\n".join(line for line in CLAUDE_MD.read_text().splitlines() if "←" in line)
    return _counts(tree, kind)


def test_claude_md_tree_states_each_test_count_once() -> None:
    """The single source: one value per kind in the ``CLAUDE.md`` tree."""
    for kind in COUNT_KINDS:
        assert len(_tree_counts(kind)) == 1, (
            f"CLAUDE.md's tree should state exactly one {kind} test count, "
            f"found {sorted(_tree_counts(kind))}"
        )


def test_readme_test_counts_match_claude_md() -> None:
    """Every count the README states equals the one in ``CLAUDE.md``'s tree."""
    readme = README.read_text()
    for kind in COUNT_KINDS:
        stated = _counts(readme, kind)
        assert stated, f"README states no {kind} test count"
        assert stated == _tree_counts(kind), (
            f"README {kind} count {sorted(stated)} != "
            f"CLAUDE.md tree {sorted(_tree_counts(kind))}"
        )


def test_readme_makes_no_absolute_grounding_or_privacy_claim() -> None:
    """The guarantees the tests do not hold stay out of the README (#257)."""
    readme = README.read_text()
    for claim in (
        "No hallucinations",
        "No data leaves your machine",
        "Nothing is sent to any cloud API",
        "100% local",
    ):
        assert claim not in readme, f"README still claims {claim!r}"


def _performance_rows(text: str) -> list[str]:
    """Table rows of the live performance table (they start with the index)."""
    return [
        line.strip()
        for line in text.splitlines()
        if line.startswith(("| raw only |", "| wiki compiled |"))
    ]


def test_readme_performance_rows_are_copied_from_evaluation_md() -> None:
    """Each README row appears verbatim in the full table."""
    readme_rows = _performance_rows(README.read_text())
    full_rows = set(_performance_rows(EVALUATION.read_text()))
    assert readme_rows, "README has no performance table"
    missing = [row for row in readme_rows if row not in full_rows]
    assert not missing, f"README rows not in docs/evaluation.md: {missing}"


def test_claude_md_has_no_historical_checklists() -> None:
    """The stale Phase 1 checklists live in CHANGELOG and git history now."""
    claude = CLAUDE_MD.read_text()
    assert "Historical Phase 1 checklists" not in claude
    assert "some checklist lines above are stale" not in claude
