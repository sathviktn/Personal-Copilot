"""Cheap consistency checks on the public docs (#257).

The repository goes public at 1.0, so the README and ``CLAUDE.md`` are part
of the product. Most of their prose cannot be asserted, but a few things can,
and each one below was found wrong in the pre-1.0 review:

* Test counts drifted: the README said "860+" while the suite had grown past
  1,400. Now the project tree in ``CLAUDE.md`` (its ``←`` lines) is the one
  place that states the current counts, and every count the public docs state
  must match it. Since the README rewrite (#280) the front page states no
  counts (the badges show the tests passing); the sentence that did moved
  with the design principles to ``docs/architecture.md``, so that document
  must state all three, and the README, the architecture doc and the
  development guide (which took the project layout) may state no other.
  Release notes in "Current Status" keep their own at-release counts; those
  are history, not current figures.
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

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "README.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"
EVALUATION = REPO_ROOT / "docs" / "evaluation.md"
ARCHITECTURE = REPO_ROOT / "docs" / "architecture.md"
DEV_GUIDE = REPO_ROOT / "docs" / "development-guide.md"
# Documents that state current test counts (or held README text that did).
COUNT_DOCS = (README, ARCHITECTURE, DEV_GUIDE)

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


def test_architecture_states_test_counts_matching_claude_md() -> None:
    """The moved "TDD throughout" row states every count, equal to the tree."""
    text = ARCHITECTURE.read_text()
    for kind in COUNT_KINDS:
        stated = _counts(text, kind)
        assert stated, f"docs/architecture.md states no {kind} test count"
        assert stated == _tree_counts(kind), (
            f"docs/architecture.md {kind} count {sorted(stated)} != "
            f"CLAUDE.md tree {sorted(_tree_counts(kind))}"
        )


@pytest.mark.parametrize("doc", COUNT_DOCS, ids=lambda p: p.name)
def test_public_docs_state_no_stale_test_count(doc: Path) -> None:
    """Any count the README or a guide states equals the one in the tree."""
    text = doc.read_text()
    for kind in COUNT_KINDS:
        stale = _counts(text, kind) - _tree_counts(kind)
        assert not stale, f"{doc.name} states stale {kind} count {sorted(stale)}"


@pytest.mark.parametrize("doc", (README, ARCHITECTURE), ids=lambda p: p.name)
def test_docs_make_no_absolute_grounding_or_privacy_claim(doc: Path) -> None:
    """The guarantees the tests do not hold stay out (#257).

    The README's feature list moved to ``docs/architecture.md`` (#280), so
    the check follows it there.
    """
    readme = doc.read_text()
    for claim in (
        "No hallucinations",
        "No data leaves your machine",
        "Nothing is sent to any cloud API",
        "100% local",
    ):
        assert claim not in readme, f"{doc.name} still claims {claim!r}"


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
