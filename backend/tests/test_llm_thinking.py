"""Opt-in model thinking for chat answers only (#291).

Thinking stays off by default (#155: about ten times slower per answer).
``LLM_THINKING`` turns it on for every chat answer, and one question can
override the server default with ``"thinking": true|false`` on ``/query``
and ``/query/stream`` (the chat UI's toggle). Only the written answer may
think: the JSON calls (agentic check, bill extraction), HyDE, contextual
retrieval and wiki compile keep it off whatever the setting, because their
output is parsed or indexed and thinking there only adds delay.

With thinking on, the answer prompt drops the old ``/no_think`` marker,
which some Qwen chat templates still honour and which would otherwise
silently keep the model from thinking.
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.core.config import settings
from app.services import chat_provider
from app.services.chat_model import answer_thinking, answer_thinking_enabled
from app.services.rag_service import OllamaAnswerer
from tests.llm_call_sites import CALL_SITES, record_chat_models

ANSWER_SITES = sorted(site for site in CALL_SITES if site.startswith("answer-"))
OTHER_SITES = sorted(set(CALL_SITES) - set(ANSWER_SITES))
DOCS = [Document(page_content="Alpha.", metadata={"file_path": "a.md"})]


def test_thinking_is_off_by_default() -> None:
    assert settings.llm_thinking is False
    assert answer_thinking_enabled() is False


@pytest.mark.parametrize("site", ANSWER_SITES)
async def test_setting_turns_thinking_on_for_answers(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "llm_thinking", True)
    constructed = record_chat_models(monkeypatch)

    await CALL_SITES[site]()

    assert constructed[0]["reasoning"] is True


@pytest.mark.parametrize("site", OTHER_SITES)
async def test_setting_never_reaches_the_other_calls(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "llm_thinking", True)
    constructed = record_chat_models(monkeypatch)

    with answer_thinking(True):
        await CALL_SITES[site]()

    assert constructed[0]["reasoning"] is False


async def test_one_question_overrides_the_setting_both_ways(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed = record_chat_models(monkeypatch)

    with answer_thinking(True):
        await OllamaAnswerer().answer("q", DOCS, "medium")
    monkeypatch.setattr(settings, "llm_thinking", True)
    with answer_thinking(False):
        await OllamaAnswerer().answer("q", DOCS, "medium")
    with answer_thinking(None):  # no choice: the setting decides
        await OllamaAnswerer().answer("q", DOCS, "medium")

    assert [kwargs["reasoning"] for kwargs in constructed] == [True, False, True]


def test_override_ends_with_its_block() -> None:
    with answer_thinking(True):
        assert answer_thinking_enabled() is True
    assert answer_thinking_enabled() is False


@pytest.mark.parametrize(("thinking", "marked"), [(False, True), (True, False)])
def test_no_think_marker_only_while_thinking_is_off(
    thinking: bool, marked: bool
) -> None:
    with answer_thinking(thinking):
        system = OllamaAnswerer()._messages("q", DOCS, "medium", None)[0]

    assert ("/no_think" in str(system.content)) is marked
    assert "Answer using ONLY the provided context" in str(system.content)


class _Chunk:
    def __init__(self, content: str) -> None:
        self.content = content


def _recording_model(seen: list[dict[str, Any]]) -> type:
    """A ``ChatOllama`` stand-in that records kwargs and answers one line."""

    class _Model:
        def __init__(self, **kwargs: Any) -> None:
            seen.append(kwargs)

        async def ainvoke(self, messages: Any) -> _Chunk:
            del messages
            return _Chunk("Robin lives in Wellington.")

        async def astream(self, messages: Any) -> AsyncIterator[_Chunk]:
            del messages
            yield _Chunk("Robin lives in Wellington.")

    return _Model


class _OneChunkRetrieval:
    """One raw chunk for every question, no wiki pages."""

    async def retrieve(self, question: str, top_k: int = 5, **kwargs: Any):
        del question, top_k
        if kwargs.get("namespace") != "raw":
            return []
        return [
            Document(
                page_content="Robin lives in Wellington.",
                metadata={"file_path": "notes/robin.md", "namespace": "raw"},
            )
        ]


@pytest.mark.parametrize("path", ["/query", "/query/stream"])
@pytest.mark.parametrize("thinking", [True, False])
def test_request_flag_reaches_the_answer_model(
    path: str, thinking: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.main import app

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(chat_provider, "ChatOllama", _recording_model(seen))
    monkeypatch.setattr("app.services.rag_service.RetrievalService", _OneChunkRetrieval)
    body = {"question": "Where does Robin live?", "thinking": thinking}

    response = TestClient(app).post(path, json=body)

    assert response.status_code == 200
    assert seen and all(kwargs["reasoning"] is thinking for kwargs in seen)


def test_request_without_the_flag_leaves_it_to_the_setting() -> None:
    from app.models.schemas import QueryRequest

    assert QueryRequest(question="q").thinking is None
