"""NUL bytes are refused where text enters the app (#258).

Postgres ``text`` cannot store U+0000. Measured before the fix: a question
with a NUL byte was still answered, but its trace INSERT failed and the
trace was lost (``tests/test_trace_store.py`` pins that), and the chat
message carrying it could not be saved either. No user types a NUL, so the
request bodies that end up in Postgres and the MCP tool inputs now refuse it
with a plain 422 / tool error before any model or database call.
"""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from mcp import Client
from pydantic import ValidationError

from app.main import app
from app.mcp_server import build_server
from app.models.schemas import (
    ConversationCreateRequest,
    MessageCreateRequest,
    QueryRequest,
    SourceCreateRequest,
)
from app.services.mcp_tools import KnowledgeTools

NUL = "\x00"


@pytest.mark.parametrize(
    "body",
    [
        {"question": f"Where{NUL} do I live?"},
        {"question": "Where do I live?", "conversation_context": f"a{NUL}b"},
        {"question": "Where do I live?", "artifact_files": [f"notes{NUL}.md"]},
    ],
)
def test_query_request_refuses_nul(body: dict[str, Any]) -> None:
    """Every text field of a question is checked, not only the question."""
    with pytest.raises(ValidationError, match="NUL"):
        QueryRequest(**body)


@pytest.mark.parametrize(
    "build",
    [
        lambda: MessageCreateRequest(role="user", content=f"hi{NUL}"),
        lambda: ConversationCreateRequest(title=f"chat{NUL}"),
        lambda: SourceCreateRequest(
            label=f"notes{NUL}", source={"type": "local", "folder_path": "/tmp"}
        ),
    ],
)
def test_stored_request_text_refuses_nul(build: Any) -> None:
    """Chat messages, chat titles and source labels are stored as text."""
    with pytest.raises(ValidationError, match="NUL"):
        build()


@pytest.mark.parametrize("path", ["/query", "/query/stream"])
def test_query_routes_answer_422_with_a_plain_message(path: str) -> None:
    """Refused before any model or database call; the reason is readable."""
    response = TestClient(app).post(path, json={"question": f"Where{NUL} do I live?"})

    assert response.status_code == 422
    assert "must not contain a NUL character" in response.text


async def test_mcp_tools_refuse_nul_before_any_service_call() -> None:
    """The MCP input schema refuses NUL the same way; nothing is retrieved.

    The services record calls instead of raising: a raise inside a tool
    would itself come back as a tool error and hide a missing check.
    """
    calls: list[str] = []

    class _Recorder:
        async def retrieve(self, *args: Any, **kwargs: Any) -> list[Document]:
            calls.append("retrieve")
            return []

    def _rag_factory() -> Any:
        calls.append("ask")
        raise RuntimeError("no answer service in this test")

    tools = KnowledgeTools(retriever=_Recorder(), rag_factory=_rag_factory)
    async with Client(build_server(tools)) as client:
        search = await client.call_tool("search_documents", {"query": f"a{NUL}b"})
        ask = await client.call_tool("ask_documents", {"question": f"a{NUL}b"})

    assert search.is_error and ask.is_error
    assert calls == []


def test_ordinary_text_still_passes() -> None:
    """Tabs, newlines and non-ASCII text are untouched."""
    request = QueryRequest(question="Wo wohne ich?\n\tÜberall ✓")

    assert request.question == "Wo wohne ich?\n\tÜberall ✓"
