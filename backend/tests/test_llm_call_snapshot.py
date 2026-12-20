"""The exact ``ChatOllama`` keyword arguments of every call site (ADR-011, #308).

ADR-011 moves the chat model behind a provider interface. Its first step must
leave the Ollama path exactly as it was: same model, address, temperature,
context size, thinking switch and JSON schema for every call. This snapshot
was written against the code *before* that refactor (commit history shows it
landing first), so it passing afterwards is the proof that nothing changed
(ADR-011, resolved question 3).

The settings that feed the kwargs are pinned, so the snapshot does not depend
on whichever env file is present. Expected values are literals, except the
three JSON schemas, which are compared with the constants that define them.
"""

from typing import Any

import pytest

from app.core.config import settings
from app.services.agentic_retrieval import CHECK_JSON_SCHEMA
from app.services.chat_model import answer_thinking
from app.services.chunk_context import CONTEXT_JSON_SCHEMA
from app.services.fact_extractor import FACT_JSON_SCHEMA
from app.services.rag_service import OllamaAnswerer
from tests.llm_call_sites import _DOCS, CALL_SITES, record_chat_models

_BASE: dict[str, Any] = {
    "model": "snapshot-model:1b",
    "base_url": "http://127.0.0.1:11434",
    "temperature": 0,
    "num_ctx": 4096,
    "reasoning": False,
}

#: Site → the kwargs its one ``ChatOllama(...)`` received before ADR-011.
SNAPSHOT: dict[str, dict[str, Any]] = {
    "answer-fast": _BASE,
    "answer-medium": _BASE,
    "answer-high": _BASE,
    "hyde": {**_BASE, "temperature": 0.3},
    "wiki-compile": _BASE,
    "chunk-context": {**_BASE, "format": CONTEXT_JSON_SCHEMA},
    "bill-extract": {**_BASE, "format": FACT_JSON_SCHEMA},
    "sufficiency-check": {**_BASE, "format": CHECK_JSON_SCHEMA},
}


@pytest.fixture(autouse=True)
def _pin_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_model", "snapshot-model:1b")
    monkeypatch.setattr(settings, "ollama_base_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "llm_num_ctx", 4096)
    monkeypatch.setattr(settings, "llm_thinking", False)


def test_snapshot_covers_every_call_site() -> None:
    assert set(SNAPSHOT) == set(CALL_SITES)


@pytest.mark.parametrize("site", sorted(CALL_SITES))
async def test_call_site_kwargs_match_snapshot(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    constructed = record_chat_models(monkeypatch)

    await CALL_SITES[site]()

    assert constructed == [SNAPSHOT[site]]


async def test_streamed_answer_kwargs_match_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed = record_chat_models(monkeypatch)

    pieces = [piece async for piece in OllamaAnswerer().stream("q", _DOCS)]

    assert pieces
    assert constructed == [_BASE]


@pytest.mark.parametrize("site", ["answer-fast", "answer-medium", "answer-high"])
async def test_answer_with_thinking_on_matches_snapshot(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat's Thinking switch (#291) changes ``reasoning`` and nothing else."""
    constructed = record_chat_models(monkeypatch)

    with answer_thinking(True):
        await CALL_SITES[site]()

    assert constructed == [{**_BASE, "reasoning": True}]


async def test_streamed_answer_with_thinking_on_matches_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed = record_chat_models(monkeypatch)

    with answer_thinking(True):
        _ = [piece async for piece in OllamaAnswerer().stream("q", _DOCS)]

    assert constructed == [{**_BASE, "reasoning": True}]
