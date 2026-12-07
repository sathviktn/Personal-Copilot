"""Every local-LLM call uses one context size, ``LLM_NUM_CTX`` (#158).

Ollama keeps one loaded instance of a model per ``num_ctx``: a request with
a different context size unloads and reloads the model. With per-mode
sizes (4096 / 8192 / 32768) the first answer after switching Fast / Medium
/ High took 7.6 s and 14.2 s instead of ~3 s warm, and a HyDE call (2048)
or a wiki compile (Ollama's default) in between forced another reload.

Since #255 one factory, :func:`app.services.chat_model.local_chat_model`,
builds every chat model; ``test_llm_reasoning_off.py`` proves nothing else
constructs one. These tests run every call site against a recording
stand-in. The setting is overridden to an unusual value so a hard-coded
8192 that merely equals the default cannot pass.
"""

import pytest

from app.core.config import Settings, settings
from app.services.rag_service import MODE_CONFIGS
from tests.llm_call_sites import CALL_SITES, record_chat_models

PINNED_NUM_CTX = 12288


@pytest.fixture(autouse=True)
def _pin_num_ctx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_num_ctx", PINNED_NUM_CTX)


def test_default_context_size_is_8192() -> None:
    """Sized for High (top-k 20) plus prompt, chat history and the answer."""
    assert Settings().llm_num_ctx == 8192


def test_modes_differ_only_in_top_k_and_style() -> None:
    for name, config in MODE_CONFIGS.items():
        assert set(config) == {"top_k", "style"}, name


async def test_every_call_site_uses_the_shared_num_ctx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer (all modes), HyDE, wiki, context, bills and the check: one size."""
    constructed = record_chat_models(monkeypatch)

    for site in sorted(CALL_SITES):
        await CALL_SITES[site]()

    assert [kwargs["num_ctx"] for kwargs in constructed] == [PINNED_NUM_CTX] * len(
        CALL_SITES
    )
