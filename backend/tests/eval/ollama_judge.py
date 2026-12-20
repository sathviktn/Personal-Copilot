"""The local faithfulness judge: DeepEval's Ollama model with thinking off.

Why a subclass (#168): DeepEval 4.3's ``OllamaModel`` sends ``generation_kwargs``
as Ollama ``options`` (so the context size can be set through the library),
but it never passes Ollama's top-level ``think`` argument, so ``qwen3`` writes
a hidden chain of thought before every structured verdict. That thinking was
almost all of the slow tier's 27 minutes for 11 cases. Its default context
(Ollama's 4096) also differed from the app's ``LLM_NUM_CTX`` (8192), so Ollama
reloaded the 9 GB model between each answer call and each judge call (#158).

The fix touches only the client: :meth:`ThinkingOffOllamaJudge.load_model`
wraps whatever client DeepEval builds in :class:`_ThinkingOffClient`, which
adds ``think=False`` to every ``chat`` call. DeepEval's own ``generate`` /
``a_generate`` (retry policy, schema parsing, multimodal handling) stay
untouched, so a DeepEval upgrade keeps working unless it renames
``load_model``. No new dependency.

Known limit (#235): with thinking off, the judge sometimes answers "no" for
a claim the context supports by plain meaning, although DeepEval's rubric
keeps "no" for a direct contradiction. On `jlpt-level-and-arrival-airport`
it scores "the flight lands at Narita" against "flight from Melbourne to
Tokyo Narita" as unsupported in every thinking-off run (six of six, with or
without other files in context, and with an added prompt rule restating the
rubric); with thinking on it answers "borderline" and scores 1.0, but takes
444 s instead of about 100 s. Kept as a recorded limit rather than paying
that for every verdict; evidence in docs/evaluation.md.
"""

from typing import Any

from deepeval.models import OllamaModel


class _ThinkingOffClient:
    """Wraps ``ollama.Client`` or ``ollama.AsyncClient``; forces ``think=False``.

    One wrapper serves both: ``chat`` returns whatever the wrapped client
    returns, a response for the sync client and an awaitable for the async
    one, so DeepEval's ``await chat_model.chat(...)`` still works.
    """

    def __init__(self, client: Any) -> None:
        self._client = client

    def chat(self, **kwargs: Any) -> Any:
        """Forward a chat call with thinking disabled."""
        return self._client.chat(**kwargs, think=False)


class ThinkingOffOllamaJudge(OllamaModel):
    """DeepEval judge on the local model, thinking off, the app's context size."""

    def __init__(self, model: str, base_url: str, num_ctx: int) -> None:
        """Build the judge.

        Args:
            model: Ollama model tag (the app's ``LLM_MODEL``).
            base_url: Ollama server URL.
            num_ctx: Context window in tokens. Pass the app's ``LLM_NUM_CTX``
                so Ollama keeps one loaded copy of the model for both the
                answers under test and the judge.
        """
        super().__init__(
            model=model,
            base_url=base_url,
            temperature=0.0,  # verdicts must not vary between runs
            generation_kwargs={"num_ctx": num_ctx},
        )

    def load_model(self, async_mode: bool = False) -> Any:
        """Return DeepEval's Ollama client wrapped to send ``think=False``."""
        return _ThinkingOffClient(super().load_model(async_mode=async_mode))


def build_judge(model: str | None = None) -> ThinkingOffOllamaJudge:
    """The judge both eval tiers use: a fixed model on the app's server and context.

    Args:
        model: Ollama tag to judge with. ``None`` means
            :data:`tests.eval.experiment_results.JUDGE_MODEL` (``qwen3:14b``),
            whichever chat model the app answers with: since #304 the app's
            default is ``qwen3.5:9b``, and every judged number in
            ``docs/evaluation.md`` was scored by ``qwen3:14b``.
    """
    from app.core.config import settings
    from tests.eval.experiment_results import JUDGE_MODEL

    return ThinkingOffOllamaJudge(
        model=model or JUDGE_MODEL,
        base_url=settings.ollama_base_url,
        num_ctx=settings.llm_num_ctx,
    )


def judge_missing_message(model: str, pulled: list[str]) -> str | None:
    """Why the judge cannot run, or ``None`` when its model is pulled.

    The judge model is no longer the app's default (#304), so a machine set up
    with ``make setup`` may not have it. The eval tiers check this before
    judging and skip with this message instead of failing on every answer.

    Args:
        model: The judge's Ollama tag.
        pulled: Model names from Ollama's ``/api/tags``.
    """
    wanted = model if ":" in model else f"{model}:latest"
    if wanted in pulled or model in pulled:
        return None
    return (
        f"judge model {model} is not pulled: run `ollama pull {model}`, or skip "
        "the judge (GOLDEN_SET_JUDGE=off for the slow tier, JUDGE=off for "
        "`make experiment`)"
    )
