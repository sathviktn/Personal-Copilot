"""The MCP server (#172): tool surface, off-by-default entry point, transports.

Three layers of evidence:

* **Surface.** The server registers exactly three tools, all annotated
  read-only, and every description says results are untrusted document
  content. A fourth tool (a write, ingest, delete, admin or file-reading
  one) has to change this test first.
* **Entry point.** ``python -m app.mcp_server`` refuses to start while
  ``MCP_SERVER_ENABLED`` is false; with it on, a real MCP client spawned over
  stdio lists the tools, which also proves nothing but protocol reaches
  stdout.
* **End to end.** The SDK's in-memory client calls all three tools against
  the test database, with the query embedder and the chat model faked.
"""

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from langchain_core.documents import Document
from mcp import Client
from mcp.client.stdio import StdioServerParameters

import app.services.retrieval as retrieval_module
from app.mcp_server import TOOL_NAMES, build_server
from app.services.mcp_tools import KnowledgeTools
from app.services.rag_service import RagService

BACKEND = Path(__file__).resolve().parents[1]


def _unit_vec(axis: int) -> list[float]:
    vec = [0.0] * 768
    vec[axis] = 1.0
    return vec


async def test_server_registers_exactly_the_three_read_only_tools() -> None:
    """No write, ingest, delete, admin or file-reading tool, ever."""
    async with Client(build_server()) as client:
        tools = (await client.list_tools()).tools

    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    assert len(tools) == 3
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.open_world_hint is False
        assert "untrusted" in (tool.description or "").lower()


def _run_entry(env_overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **env_overrides}
    return subprocess.run(
        [sys.executable, "-m", "app.mcp_server"],
        cwd=BACKEND,
        env=env,
        input="",
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_entry_point_refuses_to_start_when_disabled() -> None:
    """Off by default: exit 2, a hint on stderr, nothing on stdout."""
    result = _run_entry({"MCP_SERVER_ENABLED": "false"})

    assert result.returncode == 2
    assert result.stdout == ""
    assert "MCP_SERVER_ENABLED" in result.stderr


async def test_stdio_transport_lists_tools_when_enabled() -> None:
    """A real client spawns the server over stdio and sees the three tools."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        cwd=str(BACKEND),
        env={"MCP_SERVER_ENABLED": "true"},
    )
    async with Client(params) as client:
        names = sorted(t.name for t in (await client.list_tools()).tools)

    assert names == sorted(TOOL_NAMES)


class _StubEmbeddings:
    async def aembed_query(self, question: str) -> list[float]:
        return _unit_vec(0)


class _FakeAnswerer:
    async def answer(self, question: str, docs: list[Document], **_: Any) -> str:
        return "The ZEPHYR9 budget was approved in April."

    async def stream(self, *args: Any, **kwargs: Any):  # pragma: no cover
        yield ""


@pytest.fixture()
async def mcp_corpus(require_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """One indexed chunk, one source row, and a stubbed query embedder."""
    from conftest import reset_chunks_table
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord
    from app.models.source import SourceRecord

    await reset_chunks_table()
    async with AsyncSessionLocal() as session, session.begin():
        await session.execute(delete(SourceRecord))
        session.add(SourceRecord(type="local", label="Work", folder_path="/w"))
        session.add(
            ChunkRecord(
                file_path="work/projects.md",
                page_number=1,
                chunk_index=0,
                source_type="local",
                namespace="raw",
                file_hash="d" * 64,
                indexed_at=datetime.now(timezone.utc),
                content="Project ZEPHYR9 kickoff notes: budget approved in April.",
                embedding=_unit_vec(0),
            )
        )
    monkeypatch.setattr(
        retrieval_module, "_get_embeddings_for_running_loop", _StubEmbeddings
    )


async def test_three_tools_end_to_end_over_the_sdk_client(mcp_corpus) -> None:
    """search, ask and list_sources against the test database."""
    tools = KnowledgeTools(rag_factory=lambda: RagService(answerer=_FakeAnswerer()))

    async with Client(build_server(tools)) as client:
        search = await client.call_tool("search_documents", {"query": "ZEPHYR9"})
        ask = await client.call_tool("ask_documents", {"question": "ZEPHYR9?"})
        sources = await client.call_tool("list_sources", {})

    assert not search.is_error
    hit = search.structured_content["hits"][0]
    assert hit["file_path"] == "work/projects.md"
    assert "ZEPHYR9" in hit["text"]
    assert search.structured_content["notice"]

    assert not ask.is_error
    assert ask.structured_content["answer"].startswith("The ZEPHYR9 budget")
    assert ask.structured_content["refused"] is False
    assert ask.structured_content["sources"][0]["file_path"] == "work/projects.md"

    assert not sources.is_error
    assert [s["label"] for s in sources.structured_content["sources"]] == ["Work"]


async def test_tool_failure_is_a_tool_error_without_internals() -> None:
    """A crash below the adapter returns is_error with the API's own message."""

    class _Broken:
        async def retrieve(self, *args: Any, **kwargs: Any) -> list[Document]:
            raise RuntimeError("connection to db-host:5432 refused")

    tools = KnowledgeTools(retriever=_Broken())
    async with Client(build_server(tools)) as client:
        result = await client.call_tool("search_documents", {"query": "x"})

    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert "db-host" not in text
    assert "Ollama" in text


async def test_blank_inputs_are_rejected_before_any_service_call() -> None:
    """Whitespace-only text fails the input schema; nothing is retrieved."""

    class _MustNotRun:
        async def retrieve(self, *args: Any, **kwargs: Any) -> list[Document]:
            raise AssertionError("retrieval ran for a blank query")

    tools = KnowledgeTools(retriever=_MustNotRun())
    async with Client(build_server(tools)) as client:
        search = await client.call_tool("search_documents", {"query": "   "})
        ask = await client.call_tool("ask_documents", {"question": "\n"})

    assert search.is_error and ask.is_error
