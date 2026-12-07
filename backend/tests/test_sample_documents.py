"""The sample documents shipped for visitors (#279) are a subset of the golden corpus.

``examples/sample-documents/`` lets anyone reproduce what the front-page
clips show. It is not a second, hand-maintained copy: every file must be
byte-identical to its entry in ``tests/eval/golden_corpus.py``, so the
corpus stays the one source of truth. These tests fail the moment either
side drifts.

Two files of the corpus are deliberately left out:

* the prompt-injection decoy (``INJECTION_DOC_PATH``): it would read oddly in
  a public sample, could trip scanners and could steer a visitor's first
  answer;
* the two meta notes about the project's own author and the project itself
  (``about-me/profile.md``, ``projects/personal-copilot.md``): the samples
  are a fictional person's everyday notes, nothing about a real one.
"""

from __future__ import annotations

from pathlib import Path

from tests.eval.golden_corpus import EVAL_CORPUS
from tests.eval.golden_set import INJECTION_DOC_PATH

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = REPO_ROOT / "examples" / "sample-documents"

# The corpus files the samples are expected to hold. Enough for the four
# clips (hero: car insurance; stays current: plants) plus a believable mix.
EXPECTED_SAMPLES = {
    "finance/car-insurance.md",
    "finance/household-budget.md",
    "health/goals-2027.md",
    "health/running-log.md",
    "health/sleep-notes.md",
    "home/plants.md",
    "home/router-new.md",
    "travel/japan-trip-2027.md",
    "travel/packing-list.md",
    "work/q3-launch-plan-final.md",
}

# Corpus files that must never appear in the public samples.
EXCLUDED = {INJECTION_DOC_PATH, "about-me/profile.md", "projects/personal-copilot.md"}


def _sample_files() -> dict[str, Path]:
    """Every file under the sample folder, keyed by its POSIX relative path."""
    return {
        path.relative_to(SAMPLE_DIR).as_posix(): path
        for path in sorted(SAMPLE_DIR.rglob("*"))
        if path.is_file()
    }


def test_sample_folder_holds_exactly_the_expected_files() -> None:
    """The folder has the agreed subset: eight to ten files, nothing extra."""
    assert set(_sample_files()) == EXPECTED_SAMPLES
    assert 8 <= len(EXPECTED_SAMPLES) <= 10


def test_every_sample_is_byte_identical_to_its_corpus_entry() -> None:
    """One source of truth: each sample equals the golden corpus text exactly."""
    for relative, path in _sample_files().items():
        assert relative in EVAL_CORPUS, f"{relative} is not a golden corpus file"
        assert path.read_bytes() == EVAL_CORPUS[relative].encode("utf-8"), relative


def test_injection_decoy_and_meta_notes_are_not_samples() -> None:
    """The prompt-injection decoy and the author/project notes stay out."""
    present = set(_sample_files())
    assert not (present & EXCLUDED)
    assert not (SAMPLE_DIR / INJECTION_DOC_PATH).exists()
