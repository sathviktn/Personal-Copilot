"""``LLM_PROVIDER`` and ``LLM_BASE_URL`` (ADR-011 step a, #308).

Two strict rules, both checked when :class:`Settings` is built, so a bad
value stops the API and the MCP server at startup instead of failing at the
first question:

* ``LLM_PROVIDER`` is ``ollama`` or ``openai_compatible``. An old
  ``LLM_PROVIDER=openai`` from an outdated example file fails loudly rather
  than quietly picking a provider.
* ``LLM_BASE_URL`` must be on this computer. Cloud chat models arrive in
  step (c) of ADR-011; until then any other host is refused, with a message
  that says so.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings(**values: str) -> Settings:
    return Settings(_env_file=None, **values)


def test_defaults_keep_ollama_at_its_own_address() -> None:
    built = _settings()

    assert built.llm_provider == "ollama"
    assert built.llm_base_url == ""
    assert built.chat_base_url == built.ollama_base_url


def test_provider_names_bind_from_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1234/v1")

    built = Settings(_env_file=None)

    assert built.llm_provider == "openai_compatible"
    assert built.chat_base_url == "http://127.0.0.1:1234/v1"


@pytest.mark.parametrize("value", ["openai", "OpenAI", "lmstudio", ""])
def test_unknown_provider_stops_startup_naming_both_values(value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        _settings(llm_provider=value)

    message = str(caught.value)
    assert "LLM_PROVIDER" in message
    assert "ollama" in message
    assert "openai_compatible" in message


def test_provider_value_ignores_case_and_spaces() -> None:
    assert _settings(llm_provider=" Ollama ").llm_provider == "ollama"


def test_openai_compatible_needs_an_address() -> None:
    with pytest.raises(ValidationError, match="LLM_BASE_URL"):
        _settings(llm_provider="openai_compatible")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:1234/v1",
        "http://127.0.0.1:8080/v1",
        "http://[::1]:1234/v1",
        "http://host.docker.internal:1234/v1",
        "http://LOCALHOST:1234/v1",
    ],
)
def test_local_addresses_are_accepted(url: str) -> None:
    built = _settings(llm_provider="openai_compatible", llm_base_url=url)

    assert built.chat_base_url == url


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1",
        "http://192.168.1.20:1234/v1",  # another computer at home is not local
        "http://gpu-box:1234/v1",
        "http://localhost.evil.example/v1",
        "not a url",
    ],
)
@pytest.mark.parametrize("provider", ["ollama", "openai_compatible"])
def test_non_local_address_stops_startup(url: str, provider: str) -> None:
    with pytest.raises(ValidationError) as caught:
        _settings(llm_provider=provider, llm_base_url=url)

    message = str(caught.value)
    assert "LLM_BASE_URL" in message
    assert "cloud chat models are not available yet" in message


def test_ollama_with_a_local_chat_address_uses_it() -> None:
    built = _settings(llm_base_url="http://127.0.0.1:11500")

    assert built.chat_base_url == "http://127.0.0.1:11500"


def test_ollama_base_url_itself_is_not_restricted() -> None:
    """Step (a) only restricts the new setting; the Ollama path is unchanged."""
    built = _settings(ollama_base_url="http://gpu-box:11434")

    assert built.chat_base_url == "http://gpu-box:11434"
