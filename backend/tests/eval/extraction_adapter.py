"""Map golden-set fixtures onto the real extractor's input/output (#76).

Shared by the fast stub tier (``test_extractor_fast.py``) and the real
``qwen3:14b`` tier (``test_extraction_real.py``) so both feed the extractor
exactly the same :class:`~app.services.fact_extractor.ExtractionInput` the
Gmail sync (#73) will build from a ``GmailMessage``.
"""

from app.services.fact_extractor import ExtractionInput, FactExtractor
from tests.eval.extraction_golden_set import EmailFixture
from tests.eval.extraction_harness import ExtractionOutput


def fixture_to_input(fixture: EmailFixture) -> ExtractionInput:
    """Build the extractor's input from a fixture (HTML already stripped)."""
    return ExtractionInput(
        message_id=fixture.id,
        thread_id=fixture.id,
        sender=fixture.from_,
        subject=fixture.subject,
        received_at=fixture.received_at,
        body=fixture.body,
    )


class HarnessAdapter:
    """Satisfies the harness's ``Extractor`` Protocol around a ``FactExtractor``."""

    def __init__(self, extractor: FactExtractor) -> None:
        self._inner = extractor

    async def extract(self, message: EmailFixture) -> ExtractionOutput:
        """Run the real parse + validators and flatten for scoring."""
        result = await self._inner.extract(fixture_to_input(message))
        return ExtractionOutput.model_validate(result, from_attributes=True)
