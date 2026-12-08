"""Tests for the Phase 2 LLM Wiki compiler.

The compiler is tested with a fake LLM so the structure and prompts are
deterministic. Live model quality is covered by manual evals later; unit
tests here protect the contract.
"""

import asyncio

from langchain_core.documents import Document
from langchain_core.messages import BaseMessage


def _text(messages: list[BaseMessage]) -> str:
    """The messages' text joined, for substring checks on the prompt."""
    return "\n".join(str(message.content) for message in messages)


def _source(messages: list[BaseMessage]) -> str:
    """The file path the fenced user message names in its ``source`` attribute."""
    return str(messages[-1].content).split('source="', 1)[1].split('"', 1)[0]


class FakeWikiLLM:
    """Small async fake that records prompts and returns wiki markdown."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def ainvoke(self, messages: list[BaseMessage]) -> str:
        self.prompts.append(_text(messages))
        return (
            "# Profile\n\n"
            "## Summary\nSat builds a local-first personal copilot.\n\n"
            "## Key Facts\n- Uses private RAG.\n\n"
            "## Source References\n- about-me/bio.md\n"
        )


async def test_wiki_compiler_generates_namespaced_pages() -> None:
    """Compiled wiki pages are LangChain Documents in namespace='wiki'."""
    from app.services.wiki_compiler import WikiCompiler

    fake_llm = FakeWikiLLM()
    compiler = WikiCompiler(llm=fake_llm)
    raw_docs = [
        Document(
            page_content="Robin builds Personal Copilot with FastAPI and React.",
            metadata={"file_path": "about-me/bio.md", "source": "about-me/bio.md"},
        )
    ]

    pages = await compiler.generate_pages(raw_docs)

    assert len(pages) == 2
    assert pages[0].metadata["namespace"] == "wiki"
    assert pages[0].metadata["source_type"] == "wiki"
    assert pages[0].metadata["file_path"].startswith("wiki/")
    assert "Personal Copilot" in fake_llm.prompts[0]


async def test_wiki_compiler_adds_corpus_index_page() -> None:
    """Compilation always emits a stable corpus index page."""
    from app.services.wiki_compiler import WikiCompiler

    pages = await WikiCompiler(llm=FakeWikiLLM()).generate_pages(
        [
            Document(
                page_content="Project notes",
                metadata={"file_path": "projects/copilot.md"},
            )
        ]
    )

    index = pages[-1]
    assert index.metadata["file_path"] == "wiki/index.md"
    assert "projects/copilot.md" in index.page_content


async def test_wiki_compiler_groups_raw_chunks_by_file() -> None:
    """Multiple raw chunks from one file should produce one synthesized page."""
    from app.services.wiki_compiler import WikiCompiler

    fake_llm = FakeWikiLLM()
    pages = await WikiCompiler(llm=fake_llm).generate_pages(
        [
            Document(
                page_content="First chunk",
                metadata={"file_path": "about-me/bio.md", "chunk_index": 0},
            ),
            Document(
                page_content="Second chunk",
                metadata={"file_path": "about-me/bio.md", "chunk_index": 1},
            ),
            Document(
                page_content="Project chunk",
                metadata={"file_path": "projects/copilot.md", "chunk_index": 0},
            ),
        ]
    )

    generated_pages = pages[:-1]
    assert len(generated_pages) == 2
    assert len(fake_llm.prompts) == 2
    assert "First chunk\n\nSecond chunk" in fake_llm.prompts[0]
    assert generated_pages[0].metadata["raw_source"] == "about-me/bio.md"
    assert generated_pages[1].metadata["raw_source"] == "projects/copilot.md"


async def test_wiki_compiler_preserves_curly_braces_in_document_content() -> None:
    """JSON and code braces in replacement values must remain literal."""
    from app.services.wiki_compiler import WikiCompiler

    fake_llm = FakeWikiLLM()
    await WikiCompiler(llm=fake_llm).generate_pages(
        [
            Document(
                page_content='{"feature": {"enabled": true}}',
                metadata={"file_path": "config.json"},
            )
        ]
    )

    assert '{"feature": {"enabled": true}}' in fake_llm.prompts[0]


async def test_wiki_pages_start_with_okf_frontmatter() -> None:
    """Every generated page opens with an OKF YAML frontmatter block.

    Deterministic fields (id, category, updated, source) are stamped by
    code — never trusted to the LLM.
    """
    from app.services.wiki_compiler import WikiCompiler

    pages = await WikiCompiler(llm=FakeWikiLLM()).generate_pages(
        [
            Document(
                page_content="Robin builds Personal Copilot.",
                metadata={"file_path": "about-me/bio.md"},
            )
        ]
    )

    page = pages[0]
    body = page.page_content
    assert body.startswith("---\n")
    frontmatter = body.split("---", 2)[1]
    assert "id: about-me-bio" in frontmatter
    assert "category: about-me" in frontmatter
    assert "updated: " in frontmatter
    assert "confidence: medium" in frontmatter
    assert "source: about-me/bio.md" in frontmatter
    # The LLM's markdown body follows the frontmatter unchanged.
    assert "## Summary" in body


async def test_wiki_frontmatter_strips_llm_supplied_frontmatter() -> None:
    """If the LLM emits its own frontmatter, ours replaces it (one block only)."""
    from app.services.wiki_compiler import WikiCompiler

    class FrontmatterHappyLLM:
        async def ainvoke(self, messages: list[BaseMessage]) -> str:
            del messages
            return "---\nid: llm-made-this-up\n---\n# Page\n\nBody text."

    pages = await WikiCompiler(llm=FrontmatterHappyLLM()).generate_pages(
        [Document(page_content="text", metadata={"file_path": "work/notes.md"})]
    )

    body = pages[0].page_content
    assert body.count("---\n") == 2  # exactly one frontmatter block
    assert "llm-made-this-up" not in body
    assert "id: work-notes" in body
    assert "Body text." in body


async def test_root_level_file_gets_general_category() -> None:
    """Files with no folder land in the 'general' OKF category."""
    from app.services.wiki_compiler import WikiCompiler

    pages = await WikiCompiler(llm=FakeWikiLLM()).generate_pages(
        [Document(page_content="text", metadata={"file_path": "todo.md"})]
    )

    assert "category: general" in pages[0].page_content


async def test_index_page_has_okf_frontmatter_and_wiki_links() -> None:
    """The index is OKF too, and links entries with [[id]] syntax."""
    from app.services.wiki_compiler import WikiCompiler

    pages = await WikiCompiler(llm=FakeWikiLLM()).generate_pages(
        [
            Document(page_content="a", metadata={"file_path": "about-me/bio.md"}),
            Document(page_content="b", metadata={"file_path": "projects/copilot.md"}),
        ]
    )

    index = pages[-1]
    assert index.page_content.startswith("---\n")
    assert "id: index" in index.page_content
    assert "[[about-me-bio]]" in index.page_content
    assert "[[projects-copilot]]" in index.page_content


async def test_wiki_compiler_generates_pages_concurrently() -> None:
    """Independent file wiki prompts should start before earlier ones finish."""
    from app.services.wiki_compiler import WikiCompiler

    started: list[str] = []
    release = asyncio.Event()

    class BlockingWikiLLM:
        async def ainvoke(self, messages: list[BaseMessage]) -> str:
            file_path = _source(messages)
            started.append(file_path)
            if len(started) == 2:
                release.set()
            await release.wait()
            return "# Page"

    compiler = WikiCompiler(llm=BlockingWikiLLM())
    pages = await asyncio.wait_for(
        compiler.generate_pages(
            [
                Document(page_content="A", metadata={"file_path": "a.md"}),
                Document(page_content="B", metadata={"file_path": "b.md"}),
            ]
        ),
        timeout=1,
    )

    assert started == ["a.md", "b.md"]
    assert len(pages) == 3


async def test_wiki_compiler_limits_generation_concurrency(
    monkeypatch,
) -> None:
    """Wiki generation should cap local Ollama calls for larger corpora."""
    from app.services.wiki_compiler import WikiCompiler, settings

    monkeypatch.setattr(settings, "wiki_compile_concurrency", 2)
    active = 0
    max_active = 0

    class CountingWikiLLM:
        async def ainvoke(self, messages: list[BaseMessage]) -> str:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            return "# Page"

    pages = await WikiCompiler(llm=CountingWikiLLM()).generate_pages(
        [
            Document(page_content="A", metadata={"file_path": "a.md"}),
            Document(page_content="B", metadata={"file_path": "b.md"}),
            Document(page_content="C", metadata={"file_path": "c.md"}),
        ]
    )

    assert max_active == 2
    assert len(pages) == 4


async def test_wiki_compiler_skips_failed_page_generation() -> None:
    """One failed file summary should not abort the entire wiki compilation."""
    from app.services.wiki_compiler import WikiCompiler

    class PartiallyFailingWikiLLM:
        async def ainvoke(self, messages: list[BaseMessage]) -> str:
            file_path = _source(messages)
            if file_path == "b.md":
                raise RuntimeError("ollama timeout")
            return f"# Page for {file_path}"

    pages = await WikiCompiler(llm=PartiallyFailingWikiLLM()).generate_pages(
        [
            Document(page_content="A", metadata={"file_path": "a.md"}),
            Document(page_content="B", metadata={"file_path": "b.md"}),
            Document(page_content="C", metadata={"file_path": "c.md"}),
        ]
    )

    page_paths = [page.metadata["file_path"] for page in pages]
    assert page_paths == ["wiki/a.md", "wiki/c.md", "wiki/index.md"]


async def test_wiki_page_path_round_trips_to_its_origin_document() -> None:
    """Citations rely on this: a wiki page's path records its raw source (#157).

    The ``chunks`` table has no metadata column, so the page path itself is
    the durable record of origin. Generation and citation mapping must use
    the same two helpers or the mapping silently drifts.
    """
    from app.services.wiki_compiler import WikiCompiler
    from app.services.wiki_paths import origin_of_wiki_path, wiki_page_path

    pages = await WikiCompiler(llm=FakeWikiLLM()).generate_pages(
        [
            Document(
                page_content="Atlas notes",
                metadata={"file_path": "projects/atlas-migration.md"},
            )
        ]
    )

    page, index = pages
    assert page.metadata["file_path"] == wiki_page_path("projects/atlas-migration.md")
    assert origin_of_wiki_path(page.metadata["file_path"]) == (
        "projects/atlas-migration.md"
    )
    # The index is compiled from every page, so it has no single origin.
    assert origin_of_wiki_path(index.metadata["file_path"]) is None


def test_origin_of_wiki_path_rejects_non_wiki_paths() -> None:
    from app.services.wiki_paths import origin_of_wiki_path

    assert origin_of_wiki_path("projects/atlas-migration.md") is None
    assert origin_of_wiki_path("wiki/") is None
