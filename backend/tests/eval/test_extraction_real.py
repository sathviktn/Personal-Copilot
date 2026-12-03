"""Real-extractor tier of the bill-extraction golden set (``pytest -m eval``).

Runs the same fixtures and harness as ``test_extraction_fast.py`` against
the local ``qwen3:14b`` extractor that #76 delivers, and applies the pass
bar from docs/proactive-assistant.md §Evaluation plan:

* field accuracy (amount / currency / due_date) ≥ 90 % on positives;
* **zero** high-confidence reminders on negatives (hard gate);
* bill recall reported, not gated (the pre-filter #75 owns recall).

Until #76 lands there is no ``app.services.fact_extractor`` module, so
this file **skips with a clear reason instead of failing** — the harness is
deliberately built before the thing it measures. What #76 must provide is
spelled out in :func:`_real_extractor`.
"""

import logging

import pytest

from tests.eval.extraction_golden_set import load_fixtures
from tests.eval.extraction_harness import (
    ExtractionOutput,
    Extractor,
    evaluate,
)

pytestmark = pytest.mark.eval

FIELD_ACCURACY_BAR = 0.9
logger = logging.getLogger(__name__)


def _real_extractor() -> Extractor:
    """Adapt #76's extractor to the harness Protocol, or skip if absent.

    Contract #76 must satisfy (keep this docstring and the PR note in sync):

    * module ``app.services.fact_extractor`` exposing ``FactExtractor``
      with a no-argument constructor that reads model/base-URL settings
      from ``app.core.config``;
    * ``async def extract(self, message) -> object`` where ``message``
      has ``from_``, ``subject``, ``received_at``, ``body_text``,
      ``body_html`` and ``body`` attributes (an ``EmailFixture`` satisfies
      it; the Gmail sync's message model should too);
    * the returned object has attributes ``kind`` (``"bill"``/``"none"``)
      and, for bills, ``payee``, ``amount``, ``currency``, ``due_date``,
      ``is_autopay``, ``is_paid_receipt`` and ``confidence``
      (``"high"``/``"low"`` — the *stored* band after validators).
    """
    try:
        from app.services.fact_extractor import FactExtractor
    except ImportError:  # pragma: no cover - until #76 lands
        pytest.skip(
            "real extractor not implemented yet (#76): "
            "no app.services.fact_extractor module"
        )

    class _Adapter:
        def __init__(self) -> None:
            self._inner = FactExtractor()

        async def extract(self, message) -> ExtractionOutput:
            result = await self._inner.extract(message)
            return ExtractionOutput.model_validate(result, from_attributes=True)

    return _Adapter()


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
