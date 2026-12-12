"""Real-extractor tier of the bill-extraction golden set (``pytest -m eval``).

Runs the same fixtures and harness as ``test_extraction_fast.py`` against
the local extractor that #76 delivers (the configured ``LLM_MODEL``), and
applies the pass bar from docs/proactive-assistant.md §Evaluation plan:

* field accuracy (amount / currency / due_date) ≥ 90 % on positives;
* **zero** high-confidence reminders on negatives (hard gate);
* bill recall reported, not gated (the pre-filter #75 owns recall).

Skips only when Ollama is unreachable (``require_ollama``). Run it with
``uv run pytest tests/eval/test_extraction_real.py -m eval -q``; it makes one
LLM call per fixture (~30 calls, 15–45 s each on an M5).
"""

import logging

import pytest

from tests.eval.extraction_golden_set import load_fixtures
from tests.eval.extraction_harness import Extractor, evaluate

pytestmark = pytest.mark.eval

FIELD_ACCURACY_BAR = 0.9
logger = logging.getLogger(__name__)


def _real_extractor() -> Extractor:
    """The real ``FactExtractor`` (``LLM_MODEL`` via Ollama) behind the harness.

    :class:`~tests.eval.extraction_adapter.HarnessAdapter` maps each
    ``EmailFixture`` to the extractor's ``ExtractionInput`` (the same model
    the Gmail sync builds) and flattens the validated result for scoring;
    ``confidence`` is the *stored* band after the deterministic validators.
    """
    from app.services.fact_extractor import FactExtractor
    from tests.eval.extraction_adapter import HarnessAdapter

    return HarnessAdapter(FactExtractor())


async def test_real_extractor_meets_pass_bar(require_ollama) -> None:
    """Field accuracy ≥ 90 % on positives and zero false-high reminders."""
    extractor = _real_extractor()
    metrics = await evaluate(load_fixtures(), extractor)
    logger.info("extraction golden set: %s", metrics.summary())
    for line in metrics.mismatches:
        logger.info("  %s", line)

    assert metrics.false_high_confidence_on_negatives == 0, metrics.mismatches
    assert metrics.amount_exact_match >= FIELD_ACCURACY_BAR, metrics.summary()
    assert metrics.currency_exact_match >= FIELD_ACCURACY_BAR, metrics.summary()
    assert metrics.due_date_exact_match >= FIELD_ACCURACY_BAR, metrics.summary()
