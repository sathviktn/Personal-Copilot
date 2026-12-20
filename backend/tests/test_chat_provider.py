"""The chat-model interface and its two adapters (ADR-011 step a, #308).

The OpenAI-style adapter is tested against a fake server built on
``httpx.MockTransport``: a plain answer, a streamed answer, a JSON-schema
reply, a refused key (401), a missing model (404), a server without a model
list, and a server that is not there. No real server is needed. The Ollama
adapter's exact keyword arguments are pinned by ``test_llm_call_snapshot.py``;
here it is only checked for what it reports and that it builds through the
recorder.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.core.config import settings
from app.services import chat_provider
from app.services.chat_provider import (
    ChatAuthRefused,
    ChatCapabilities,
    ChatModelNotFound,
    ChatServerUnavailable,
    OllamaProvider,
    OpenAICompatibleProvider,
    active_provider,
)
from tests.llm_call_sites import record_chat_models

BASE = "http://127.0.0.1:1234/v1"
MODEL = "local-model-7b"
MESSAGES = [SystemMessage(content="Be brief."), HumanMessage(content="Hi?")]

Handler = Callable[[httpx.Request], httpx.Response]


def _provider(handler: Handler) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        base_url=BASE, model=MODEL, transport=httpx.MockTransport(handler)
    )


def _completion(text: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def _sse(*pieces: str, space: bool = True) -> httpx.Response:
    gap = " " if space else ""
    lines = [
        f"data:{gap}" + json.dumps({"choices": [{"delta": {"content": piece}}]})
        for piece in pieces
    ]
    # A role-only first delta and an empty one, as real servers send.
    lines.insert(0, "data: " + json.dumps({"choices": [{"delta": {"role": "x"}}]}))
    lines.append("data: " + json.dumps({"choices": [{"delta": {"content": ""}}]}))
    lines.append(": keep-alive comment")
    lines.append("data: [DONE]")
    body = "\n\n".join(lines) + "\n\n"
    return httpx.Response(
        200, content=body.encode(), headers={"content-type": "text/event-stream"}
    )


class _Recorder:
    """A fake server that remembers every request it got."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)

    def body(self, index: int = 0) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


# --- answer -----------------------------------------------------------------


async def test_answer_posts_chat_completions_and_returns_the_text() -> None:
    server = _Recorder(lambda _r: _completion("  Hello.  "))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    text = await model.answer(MESSAGES)

    assert text == "  Hello.  "  # callers strip, as with Ollama
    request = server.requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{BASE}/chat/completions"
    assert server.body() == {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hi?"},
        ],
        "temperature": 0,
        "stream": False,
    }


async def test_no_thinking_or_context_field_is_sent() -> None:
    """ADR-011: no standard field exists, so none is guessed."""
    server = _Recorder(lambda _r: _completion("ok"))
    model = _provider(server).chat_model(temperature=0.3, thinking=True)

    await model.answer(MESSAGES)

    assert set(server.body()) == {"model", "messages", "temperature", "stream"}
    assert server.body()["temperature"] == 0.3


async def test_assistant_turns_are_sent_as_assistant() -> None:
    server = _Recorder(lambda _r: _completion("ok"))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    await model.answer([AIMessage(content="Earlier answer.")])

    assert server.body()["messages"] == [
        {"role": "assistant", "content": "Earlier answer."}
    ]


async def test_no_authorization_header_is_sent() -> None:
    """No key exists in step (a)."""
    server = _Recorder(lambda _r: _completion("ok"))

    await _provider(server).chat_model(temperature=0, thinking=False).answer(MESSAGES)

    assert "authorization" not in server.requests[0].headers


async def test_ainvoke_shim_returns_an_ai_message() -> None:
    """The duck type every caller already uses (``.ainvoke(...).content``)."""
    server = _Recorder(lambda _r: _completion("Hello."))
    model = _provider(server).build(temperature=0, thinking=False, json_schema=None)

    response = await model.ainvoke(MESSAGES)

    assert response.content == "Hello."


async def test_reply_without_text_is_a_server_error() -> None:
    server = _Recorder(lambda _r: httpx.Response(200, json={"choices": []}))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatServerUnavailable):
        await model.answer(MESSAGES)


# --- stream -----------------------------------------------------------------


@pytest.mark.parametrize("space", [True, False])
async def test_stream_yields_text_pieces_only(space: bool) -> None:
    server = _Recorder(lambda _r: _sse("Hel", "lo", ".", space=space))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    pieces = [piece async for piece in model.stream(MESSAGES)]

    assert pieces == ["Hel", "lo", "."]
    assert server.body()["stream"] is True


async def test_astream_shim_yields_chunks_with_content() -> None:
    server = _Recorder(lambda _r: _sse("A", "B"))
    model = _provider(server).build(temperature=0, thinking=False, json_schema=None)

    pieces = [chunk.content async for chunk in model.astream(MESSAGES)]

    assert pieces == ["A", "B"]


async def test_stream_error_status_raises_before_any_piece() -> None:
    server = _Recorder(lambda _r: httpx.Response(404, text="no such model"))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatModelNotFound):
        _ = [piece async for piece in model.stream(MESSAGES)]


async def test_stream_skips_malformed_lines() -> None:
    body = 'data: {not json}\n\ndata: {"choices": [{"delta": {"content": "ok"}}]}\n\n'
    server = _Recorder(lambda _r: httpx.Response(200, content=body.encode()))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    assert [piece async for piece in model.stream(MESSAGES)] == ["ok"]


# --- JSON reply -------------------------------------------------------------


async def test_answer_json_sends_the_schema_as_response_format() -> None:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    server = _Recorder(lambda _r: _completion('{"ok": true}'))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    raw = await model.answer_json(MESSAGES, schema)

    assert json.loads(raw) == {"ok": True}
    assert server.body()["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "schema": schema, "strict": True},
    }


async def test_ainvoke_shim_uses_the_schema_bound_at_build() -> None:
    schema = {"type": "object"}
    server = _Recorder(lambda _r: _completion("{}"))
    model = _provider(server).build(temperature=0, thinking=False, json_schema=schema)

    await model.ainvoke(MESSAGES)

    assert server.body()["response_format"]["json_schema"]["schema"] == schema


# --- errors -----------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_key_raises_auth_refused(status: int) -> None:
    server = _Recorder(lambda _r: httpx.Response(status, text="secret prompt echo"))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatAuthRefused) as caught:
        await model.answer(MESSAGES)

    assert caught.value.status == status
    assert "secret prompt echo" not in str(caught.value)  # never the body (#254)


async def test_missing_model_raises_model_not_found() -> None:
    server = _Recorder(lambda _r: httpx.Response(404, text="prompt echo"))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatModelNotFound) as caught:
        await model.answer(MESSAGES)

    assert caught.value.model == MODEL
    assert "prompt echo" not in str(caught.value)


async def test_other_status_raises_unavailable() -> None:
    server = _Recorder(lambda _r: httpx.Response(500, text="boom"))
    model = _provider(server).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatServerUnavailable) as caught:
        await model.answer(MESSAGES)

    assert caught.value.status == 500


async def test_unreachable_server_raises_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    model = _provider(refuse).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatServerUnavailable) as caught:
        await model.answer(MESSAGES)

    assert caught.value.status is None


async def test_redirects_are_not_followed() -> None:
    """A redirect could carry a later key elsewhere (ADR-011 R2)."""
    server = _Recorder(
        lambda _r: httpx.Response(307, headers={"location": "http://evil.test/"})
    )
    model = _provider(server).chat_model(temperature=0, thinking=False)

    with pytest.raises(ChatServerUnavailable):
        await model.answer(MESSAGES)

    assert len(server.requests) == 1


# --- model list and capabilities -------------------------------------------


async def test_list_models_reads_the_ids() -> None:
    server = _Recorder(
        lambda _r: httpx.Response(200, json={"data": [{"id": MODEL}, {"id": "b"}]})
    )

    assert await _provider(server).list_models() == [MODEL, "b"]
    assert str(server.requests[0].url) == f"{BASE}/models"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404),
        httpx.Response(200, json={"object": "list"}),
        httpx.Response(200, json=["not", "a", "dict"]),
        httpx.Response(200, text="not json"),
    ],
)
async def test_missing_model_list_is_none(response: httpx.Response) -> None:
    assert await _provider(lambda _r: response).list_models() is None


async def test_unreachable_model_list_is_none() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert await _provider(refuse).list_models() is None


async def test_openai_capabilities_claim_only_what_is_proven() -> None:
    """ADR-011: "if Test connection cannot prove a capability, the app treats
    it as missing". Test connection arrives in step (b)."""
    server = _Recorder(lambda _r: httpx.Response(200, json={"data": [{"id": MODEL}]}))

    capabilities = await _provider(server).capabilities()

    assert capabilities == ChatCapabilities(
        model_found=True,
        streaming=True,
        json_schema=False,
        thinking_control=False,
        context_size_control=False,
        is_local=True,
    )
    assert _provider(server).supports_json_schema() is False


async def test_openai_capabilities_model_not_listed() -> None:
    server = _Recorder(lambda _r: httpx.Response(200, json={"data": [{"id": "x"}]}))

    assert (await _provider(server).capabilities()).model_found is False


async def test_ollama_capabilities_are_fixed() -> None:
    provider = OllamaProvider(base_url="http://127.0.0.1:11434", model=MODEL)

    assert await provider.capabilities() == ChatCapabilities(
        model_found=True,
        streaming=True,
        json_schema=True,
        thinking_control=True,
        context_size_control=True,
        is_local=True,
    )
    assert provider.supports_json_schema() is True
    assert provider.kind == "ollama"


async def test_ollama_capabilities_report_a_remote_ollama_as_not_local() -> None:
    provider = OllamaProvider(base_url="http://gpu-box:11434", model=MODEL)

    assert (await provider.capabilities()).is_local is False


# --- Ollama adapter through the ADR interface ------------------------------


async def test_ollama_chat_model_answers_through_chat_ollama(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed = record_chat_models(monkeypatch)
    provider = OllamaProvider(base_url="http://127.0.0.1:11434", model=MODEL)
    model = provider.chat_model(temperature=0, thinking=False)

    assert await model.answer(MESSAGES)
    assert [piece async for piece in model.stream(MESSAGES)]
    assert await model.answer_json(MESSAGES, {"type": "object"})

    assert [kwargs.get("format") for kwargs in constructed] == [
        None,
        None,
        {"type": "object"},
    ]
    assert all(kwargs["reasoning"] is False for kwargs in constructed)


# --- the active provider ----------------------------------------------------


def test_active_provider_follows_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert active_provider().kind == "ollama"

    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_base_url", BASE)
    provider = active_provider()

    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.base_url == BASE
    assert provider.model == settings.llm_model


def test_module_names_the_two_kinds() -> None:
    assert chat_provider.PROVIDER_KINDS == ("ollama", "openai_compatible")
