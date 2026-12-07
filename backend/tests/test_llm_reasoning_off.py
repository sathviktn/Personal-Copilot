"""Every local-LLM call must disable model "thinking" via the API (#155).

``qwen3`` is a reasoning model: unless told otherwise it writes a hidden
chain of thought before the visible answer. The prompts carry a
``/no_think`` marker, but current Ollama ignores that soft switch; thinking
is controlled by the ``think`` request parameter, which ``ChatOllama``
exposes as ``reasoning``. Measured on the reference machine, the same
one-sentence grounded answer took 26.6 s with the parameter unset and 2.3 s
with it ``False`` — so a missing kwarg here is a tenfold latency regression
that no functional test would notice.

Since #255 one factory, :func:`app.services.chat_model.local_chat_model`,
builds every chat model. These tests pin the kwarg there, prove every call
site goes through it, and prove nothing else in ``app/`` constructs a
``ChatOllama`` of its own.
"""

import ast
from pathlib import Path

import pytest

from app.services.chat_model import local_chat_model
from tests.llm_call_sites import CALL_SITES, record_chat_models

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_factory_disables_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed = record_chat_models(monkeypatch)

    local_chat_model()
    local_chat_model(temperature=0.3, json_schema={"type": "object"})

    assert [kwargs["reasoning"] for kwargs in constructed] == [False, False]


@pytest.mark.parametrize("site", sorted(CALL_SITES))
async def test_every_call_site_disables_reasoning(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    constructed = record_chat_models(monkeypatch)

    await CALL_SITES[site]()

    assert len(constructed) == 1
    assert constructed[0]["reasoning"] is False


def test_only_the_factory_names_chat_ollama() -> None:
    """A new ``ChatOllama(...)`` elsewhere would bypass both settings."""
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        if path.name == "chat_model.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            named = getattr(node, "id", None) or getattr(node, "attr", None)
            imported = []
            if isinstance(node, ast.Import | ast.ImportFrom):
                imported = [alias.name for alias in node.names]
            if named == "ChatOllama" or "ChatOllama" in imported:
                offenders.append(str(path.relative_to(APP_DIR)))

    assert offenders == []
