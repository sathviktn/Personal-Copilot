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


def test_build_judge_uses_the_app_settings(clients) -> None:
    from app.core.config import settings

    judge = ollama_judge.build_judge()

    assert judge.name == settings.llm_model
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
