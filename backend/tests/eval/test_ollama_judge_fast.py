"""The faithfulness judge calls Ollama with thinking off and the app's context.

Deterministic, no Ollama: the Ollama client is replaced by a recorder, so the
test pins *what is sent*. Why it matters (#168): DeepEval's stock
``OllamaModel`` leaves ``qwen3`` thinking on, which made the 11-case slow run
take 27 minutes, and asks for Ollama's default context, which made Ollama
reload the model away from the app's ``LLM_NUM_CTX`` between every answer
and every judge call.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from tests.eval import ollama_judge


class _Verdict(BaseModel):
    verdict: str


class _RecordingClient:
    """Stands in for ``ollama.Client`` / ``ollama.AsyncClient``."""

    def __init__(self, is_async: bool) -> None:
        self.is_async = is_async
        self.calls: list[dict[str, Any]] = []

    def chat(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        response = SimpleNamespace(
            message=SimpleNamespace(content='{"verdict": "yes"}')
        )
        if not self.is_async:
            return response

        async def _reply() -> Any:
            return response

        return _reply()


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> dict[bool, _RecordingClient]:
    """Replace the client DeepEval builds with one recorder per mode."""
    from deepeval.models import OllamaModel

    recorders = {False: _RecordingClient(False), True: _RecordingClient(True)}
    monkeypatch.setattr(
        OllamaModel,
        "load_model",
        lambda self, async_mode=False: recorders[async_mode],
    )
    return recorders


def _judge() -> ollama_judge.ThinkingOffOllamaJudge:
    return ollama_judge.ThinkingOffOllamaJudge(
        model="qwen3:14b", base_url="http://ollama.test:11434", num_ctx=8192
    )


def test_sync_generate_sends_think_false_and_app_context(clients) -> None:
    result, cost = _judge().generate("Is it supported?", schema=_Verdict)

    assert result == _Verdict(verdict="yes")
    assert cost == 0
    call = clients[False].calls[-1]
    assert call["think"] is False
    assert call["options"]["num_ctx"] == 8192
    assert call["options"]["temperature"] == 0.0
    assert call["model"] == "qwen3:14b"


async def test_async_generate_sends_think_false_and_app_context(clients) -> None:
    result, _ = await _judge().a_generate("Is it supported?", schema=_Verdict)

    assert result == _Verdict(verdict="yes")
    call = clients[True].calls[-1]
    assert call["think"] is False
    assert call["options"]["num_ctx"] == 8192


def test_build_judge_uses_the_app_server_and_context(clients) -> None:
    """Server and context come from the app; the model is the fixed judge (#304)."""
    from app.core.config import settings
    from tests.eval.experiment_results import JUDGE_MODEL

    judge = ollama_judge.build_judge()

    assert judge.name == JUDGE_MODEL
    assert judge.base_url == settings.ollama_base_url.rstrip("/")
    judge.generate("plain text prompt")
    assert clients[False].calls[-1]["options"]["num_ctx"] == settings.llm_num_ctx


def test_build_judge_can_hold_the_model_constant(clients) -> None:
    """The experiment runner judges every row with one model (#290)."""
    from app.core.config import settings

    judge = ollama_judge.build_judge(model="judge-model:1b")

    assert judge.name == "judge-model:1b"
    judge.generate("plain text prompt")
    call = clients[False].calls[-1]
    assert call["model"] == "judge-model:1b"
    assert call["options"]["num_ctx"] == settings.llm_num_ctx


# -- the judge model is fixed, not the app's chat model (#304) ---------------


def test_build_judge_defaults_to_the_fixed_judge_model(monkeypatch) -> None:
    """The slow tier and the runner judge with one model, whatever LLM_MODEL is."""
    from app.core.config import settings
    from tests.eval.experiment_results import JUDGE_MODEL

    monkeypatch.setattr(settings, "llm_model", "some-chat-model:1b")
    assert ollama_judge.build_judge().name == JUDGE_MODEL
    assert ollama_judge.build_judge(model="other:2b").name == "other:2b"


@pytest.mark.parametrize(
    "pulled", [["qwen3:14b", "nomic-embed-text:latest"], ["qwen3:14b"]]
)
def test_judge_present_means_no_message(pulled: list[str]) -> None:
    assert ollama_judge.judge_missing_message("qwen3:14b", pulled) is None


def test_untagged_judge_matches_latest() -> None:
    assert ollama_judge.judge_missing_message("judge", ["judge:latest"]) is None


def test_missing_judge_names_the_pull_and_the_way_round_it() -> None:
    message = ollama_judge.judge_missing_message(
        "qwen3:14b", ["qwen3.5:9b", "nomic-embed-text:latest"]
    )
    assert message is not None
    assert "ollama pull qwen3:14b" in message
    assert "GOLDEN_SET_JUDGE=off" in message
    assert "JUDGE=off" in message
