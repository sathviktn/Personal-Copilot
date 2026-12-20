"""The chat-model interface and its two adapters (ADR-011 step a, #308).

ADR-011 makes the chat model a choice: Ollama as before, or any server that
speaks the OpenAI-style chat protocol (LM Studio, llama.cpp's server, vLLM).
This module holds the interface and both adapters; :mod:`app.services.chat_model`
stays the one entry point every caller uses, so no caller changes.

Load-bearing decisions:

* **The Ollama path is today's code, moved.** :meth:`OllamaProvider.build`
  constructs ``ChatOllama`` with exactly the keyword arguments
  ``local_chat_model`` used before (``reasoning``, one ``num_ctx``, ``format=``
  for JSON calls; #155, #158, #291). ``tests/test_llm_call_snapshot.py`` pins
  them. ``ChatOllama`` is looked up from this module at call time, so tests
  replace that one name to record or fake every call, and
  ``tests/test_llm_reasoning_off.py`` fails if anything else names it.
* **The OpenAI-style adapter is plain ``httpx``** (no new dependency): one
  request, one streamed request (server-sent events) and one model list. On
  the path that will carry an API key in step (b), every header and log line
  stays in our hands. Redirects are never followed (R2). Error bodies are
  never read into an exception or a log line: they can echo the prompt, which
  holds passages (the #254 rule).
* **Capabilities claim only what is proven.** ADR-011: "if Test connection
  cannot prove a capability, the app treats it as missing". Test connection
  arrives in step (b), so an OpenAI-style server reports no JSON-schema
  replies, no thinking control and no context-size control. The features
  that need a fixed reply shape read :meth:`supports_json_schema` (a static
  answer, so no question ever waits on a probe) and say plainly that they
  cannot run.
* **No guessed fields.** No server-specific thinking switch or context-size
  field is sent; only the OpenAI ``response_format`` JSON schema that the ADR
  names, and only from :meth:`OpenAICompatibleChatModel.answer_json`.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol

import httpx
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_ollama import ChatOllama

from app.core.config import LLM_PROVIDERS, is_local_address, settings

ProviderKind = Literal["ollama", "openai_compatible"]
#: The two kinds, in the order the settings name them.
PROVIDER_KINDS: Final[tuple[ProviderKind, ...]] = LLM_PROVIDERS

#: How long to wait for a chat server to accept the connection. The answer
#: itself has no time limit, as with ``ChatOllama``: a long High answer on a
#: slow machine must not be cut off.
CONNECT_TIMEOUT_SECONDS: Final = 10.0
#: The model list is a health probe: same 2 s budget as ``/health``'s.
MODEL_LIST_TIMEOUT_SECONDS: Final = 2.0
#: OpenAI-style role for each LangChain message type.
_ROLES: Final = {"system": "system", "human": "user", "ai": "assistant"}


class ChatProviderError(Exception):
    """A chat server answered with an error, or not at all.

    Carries the HTTP status only (``None`` when nothing answered): never the
    response body, which can echo the prompt.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ChatAuthRefused(ChatProviderError):
    """The server refused the request's credentials (HTTP 401 or 403)."""


class ChatModelNotFound(ChatProviderError):
    """The server has no model of the configured name (HTTP 404)."""

    def __init__(self, model: str) -> None:
        super().__init__(f"the chat server has no model named {model}", 404)
        self.model = model


class ChatServerUnavailable(ChatProviderError):
    """The server did not answer, or answered with anything else unusable."""


class JsonRepliesUnsupported(RuntimeError):
    """A feature needs a fixed reply shape the chat server cannot promise.

    The message is ours (no model or document text), written for the user,
    so callers may log it as it is (ADR-011, "Capability gaps").
    """


@dataclass(frozen=True)
class ChatCapabilities:
    """What one configured chat model can do."""

    model_found: bool
    streaming: bool
    json_schema: bool  # replies can be forced to a JSON schema
    thinking_control: bool  # thinking can be switched off per call
    context_size_control: bool  # the app can set the context size
    is_local: bool  # address is on this machine (config.LOCAL_CHAT_HOSTS)


class ChatModel(Protocol):
    """One chat call: the app's whole need from a provider."""

    async def answer(self, messages: list[BaseMessage]) -> str:
        """The whole reply to ``messages``."""

    def stream(self, messages: list[BaseMessage]) -> AsyncIterator[str]:
        """The reply as text pieces while it is written."""

    async def answer_json(
        self, messages: list[BaseMessage], schema: dict[str, Any]
    ) -> str:
        """The reply, forced to JSON of ``schema``'s shape."""


class ChatProvider(Protocol):
    """Builds chat models with the shared settings and reports capabilities.

    :meth:`build` returns what the app's callers already use: an object
    with ``ainvoke(messages)`` returning a message with ``.content`` and
    ``astream(messages)`` yielding chunks with ``.content``.
    """

    kind: ProviderKind

    def chat_model(self, *, temperature: float, thinking: bool) -> ChatModel:
        """A chat model behind the ADR-011 interface."""

    def build(
        self,
        *,
        temperature: float,
        thinking: bool,
        json_schema: dict[str, Any] | None,
    ) -> Any:
        """A LangChain-style model (``ainvoke`` / ``astream``) for the callers."""

    def supports_json_schema(self) -> bool:
        """Whether a JSON-schema reply is known to work, without a request."""

    async def capabilities(self) -> ChatCapabilities:
        """What this configured model can do."""


def _text(content: Any) -> str:
    """A LangChain message's content as plain text."""
    return content if isinstance(content, str) else str(content)


# --- Ollama -----------------------------------------------------------------


class OllamaProvider:
    """Today's Ollama path, unchanged in behaviour (ADR-011 D3)."""

    kind: ProviderKind = "ollama"

    def __init__(self, *, base_url: str, model: str) -> None:
        self.base_url = base_url
        self.model = model

    def build(
        self,
        *,
        temperature: float,
        thinking: bool,
        json_schema: dict[str, Any] | None,
        stand_in: Any = None,
    ) -> Any:
        """A ``ChatOllama`` (or a test's stand-in) with the shared settings.

        Args:
            temperature: Sampling temperature.
            thinking: Ollama's ``think`` switch; off except for opted-in
                chat answers (#155, #291).
            json_schema: Sent as ``format=`` so the reply is that JSON shape.
            stand_in: A ``ChatOllama`` replacement some services accept
                for tests; ``None`` means ``ChatOllama`` itself.
        """
        kwargs: dict[str, Any] = {
            "model": self.model,
            "base_url": self.base_url,
            "temperature": temperature,
            "num_ctx": settings.llm_num_ctx,  # one size for every call (#158)
            "reasoning": thinking,  # the API switch, not /no_think (#155, #291)
        }
        if json_schema is not None:
            kwargs["format"] = json_schema
        return (stand_in or ChatOllama)(**kwargs)

    def chat_model(self, *, temperature: float, thinking: bool) -> ChatModel:
        """The ADR-011 interface over :meth:`build`."""
        return OllamaChatModel(self, temperature=temperature, thinking=thinking)

    def supports_json_schema(self) -> bool:
        """Always: Ollama's ``format=`` forces the shape."""
        return True

    async def capabilities(self) -> ChatCapabilities:
        """Fixed: Ollama can do everything the app asks (ADR-011)."""
        return ChatCapabilities(
            model_found=True,
            streaming=True,
            json_schema=True,
            thinking_control=True,
            context_size_control=True,
            is_local=is_local_address(self.base_url),
        )


class OllamaChatModel:
    """:class:`ChatModel` for Ollama: one ``ChatOllama`` per call."""

    def __init__(
        self, provider: OllamaProvider, *, temperature: float, thinking: bool
    ) -> None:
        self._provider = provider
        self._temperature = temperature
        self._thinking = thinking

    def _llm(self, json_schema: dict[str, Any] | None = None) -> Any:
        return self._provider.build(
            temperature=self._temperature,
            thinking=self._thinking,
            json_schema=json_schema,
        )

    async def answer(self, messages: list[BaseMessage]) -> str:
        """The whole reply, through ``ChatOllama.ainvoke``."""
        return _text((await self._llm().ainvoke(messages)).content)

    async def stream(self, messages: list[BaseMessage]) -> AsyncIterator[str]:
        """Text pieces from ``ChatOllama.astream``; empty ones skipped."""
        async for chunk in self._llm().astream(messages):
            if isinstance(chunk.content, str) and chunk.content:
                yield chunk.content

    async def answer_json(
        self, messages: list[BaseMessage], schema: dict[str, Any]
    ) -> str:
        """The reply with ``format=schema``."""
        return _text((await self._llm(schema).ainvoke(messages)).content)


# --- OpenAI-style -----------------------------------------------------------


def _raise_for_status(response: httpx.Response, model: str) -> None:
    """Map an error status to a typed error; the body is never read."""
    status = response.status_code
    if status in (401, 403):
        raise ChatAuthRefused("the chat server refused the request", status)
    if status == 404:
        raise ChatModelNotFound(model)
    if status >= 300:  # redirects too: they are never followed (R2)
        raise ChatServerUnavailable("the chat server is not answering", status)


def _message_text(payload: Any) -> str:
    """``choices[0].message.content`` of a completion, or raise."""
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ChatServerUnavailable("the chat server sent no reply text") from exc
    if not isinstance(content, str):
        raise ChatServerUnavailable("the chat server sent no reply text")
    return content


def _delta_text(line: str) -> str | None:
    """The text piece of one server-sent-events line, or ``None``.

    Skips comments, ``[DONE]``, role-only and empty deltas, and lines that
    are not JSON: a server's odd keep-alive never ends the answer.
    """
    if not line.startswith("data:"):
        return None
    data = line[len("data:") :].strip()
    if not data or data == "[DONE]":
        return None
    try:
        content = json.loads(data)["choices"][0]["delta"].get("content")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
    return content if isinstance(content, str) and content else None


class OpenAICompatibleProvider:
    """A server speaking ``POST /chat/completions`` and ``GET /models``."""

    kind: ProviderKind = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._transport = transport  # tests pass an httpx.MockTransport

    def client(self, timeout: httpx.Timeout | float) -> httpx.AsyncClient:
        """An HTTP client for this server only; it follows no redirects."""
        return httpx.AsyncClient(
            transport=self._transport, timeout=timeout, follow_redirects=False
        )

    def build(
        self,
        *,
        temperature: float,
        thinking: bool,
        json_schema: dict[str, Any] | None,
    ) -> "OpenAICompatibleChatModel":
        """A model with the LangChain-style shims bound to ``json_schema``."""
        return OpenAICompatibleChatModel(
            self, temperature=temperature, json_schema=json_schema
        )

    def chat_model(self, *, temperature: float, thinking: bool) -> ChatModel:
        """The ADR-011 interface.

        ``thinking`` is accepted and not sent: there is no standard field,
        and the ADR does not guess a server's name for it.
        """
        return self.build(temperature=temperature, thinking=thinking, json_schema=None)

    def supports_json_schema(self) -> bool:
        """Not proven until Test connection (ADR-011 step b): treated as no."""
        return False

    async def list_models(self) -> list[str] | None:
        """The ids ``GET /models`` lists, or ``None`` when it lists nothing usable."""
        try:
            async with self.client(MODEL_LIST_TIMEOUT_SECONDS) as client:
                response = await client.get(f"{self.base_url}/models")
            if response.status_code != 200:
                return None
            data = response.json().get("data")
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        if not isinstance(data, list):
            return None
        ids = (item.get("id") for item in data if isinstance(item, dict))
        return [model_id for model_id in ids if isinstance(model_id, str)]

    async def capabilities(self) -> ChatCapabilities:
        """Model found from the list; everything unproven reported as missing."""
        models = await self.list_models()
        return ChatCapabilities(
            model_found=models is not None and self.model in models,
            streaming=True,
            json_schema=self.supports_json_schema(),
            thinking_control=False,
            context_size_control=False,
            is_local=is_local_address(self.base_url),
        )


class OpenAICompatibleChatModel:
    """:class:`ChatModel` over ``POST {base}/chat/completions``.

    Also offers ``ainvoke`` / ``astream`` so every existing caller works on it
    unchanged, as it does on ``ChatOllama``.
    """

    def __init__(
        self,
        provider: OpenAICompatibleProvider,
        *,
        temperature: float,
        json_schema: dict[str, Any] | None,
    ) -> None:
        self._provider = provider
        self._temperature = temperature
        self._json_schema = json_schema

    def _body(
        self,
        messages: list[BaseMessage],
        *,
        stream: bool,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._provider.model,
            "messages": [
                {"role": _ROLES.get(m.type, "user"), "content": _text(m.content)}
                for m in messages
            ],
            "temperature": self._temperature,
            "stream": stream,
        }
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "reply", "schema": schema, "strict": True},
            }
        return body

    async def _complete(self, body: dict[str, Any]) -> str:
        """One non-streamed request; the reply text."""
        timeout = httpx.Timeout(None, connect=CONNECT_TIMEOUT_SECONDS)
        url = f"{self._provider.base_url}/chat/completions"
        try:
            async with self._provider.client(timeout) as client:
                response = await client.post(url, json=body)
                _raise_for_status(response, self._provider.model)
                payload = response.json()
        except httpx.HTTPError as exc:
            raise ChatServerUnavailable("the chat server is not answering") from exc
        except ValueError as exc:  # a 200 whose body is not JSON
            raise ChatServerUnavailable("the chat server sent no reply text") from exc
        return _message_text(payload)

    async def answer(self, messages: list[BaseMessage]) -> str:
        """The whole reply."""
        return await self._complete(self._body(messages, stream=False))

    async def answer_json(
        self, messages: list[BaseMessage], schema: dict[str, Any]
    ) -> str:
        """The reply with OpenAI's ``response_format`` JSON schema."""
        return await self._complete(self._body(messages, stream=False, schema=schema))

    async def stream(self, messages: list[BaseMessage]) -> AsyncIterator[str]:
        """Text pieces from a ``stream: true`` request, as the server sends them."""
        timeout = httpx.Timeout(None, connect=CONNECT_TIMEOUT_SECONDS)
        url = f"{self._provider.base_url}/chat/completions"
        body = self._body(messages, stream=True)
        try:
            async with self._provider.client(timeout) as client:
                async with client.stream("POST", url, json=body) as response:
                    _raise_for_status(response, self._provider.model)
                    async for line in response.aiter_lines():
                        piece = _delta_text(line)
                        if piece is not None:
                            yield piece
        except httpx.HTTPError as exc:
            raise ChatServerUnavailable("the chat server is not answering") from exc

    async def ainvoke(self, messages: list[BaseMessage]) -> AIMessage:
        """LangChain-style shim: the reply as an ``AIMessage``."""
        if self._json_schema is not None:
            return AIMessage(
                content=await self.answer_json(messages, self._json_schema)
            )
        return AIMessage(content=await self.answer(messages))

    async def astream(
        self, messages: list[BaseMessage]
    ) -> AsyncIterator[AIMessageChunk]:
        """LangChain-style shim: each text piece as an ``AIMessageChunk``."""
        async for piece in self.stream(messages):
            yield AIMessageChunk(content=piece)


def ollama_provider() -> OllamaProvider:
    """The Ollama adapter at the configured chat address."""
    return OllamaProvider(base_url=settings.chat_base_url, model=settings.llm_model)


def active_provider() -> OllamaProvider | OpenAICompatibleProvider:
    """The provider the settings choose, built fresh for each call.

    Fresh, not cached, so a test (or step b's in-app setting) that changes
    the settings takes effect on the next call.
    """
    if settings.llm_provider == "openai_compatible":
        return OpenAICompatibleProvider(
            base_url=settings.chat_base_url, model=settings.llm_model
        )
    return ollama_provider()
