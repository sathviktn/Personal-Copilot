"""LLM Wiki compiler.

The compiler turns raw retrieved/source documents into structured
Markdown wiki pages, then stores those pages as `namespace="wiki"`
chunks. Generation is dependency-injected so tests use a fake LLM while
the app uses local Ollama.

Pages conform to Google's Open Knowledge Format (OKF, June 2026): each
opens with a YAML frontmatter block (``id``, ``category``, ``updated``,
``confidence``, ``source``) and cross-links related entries with
``[[id]]`` syntax. The deterministic frontmatter fields are stamped by
*code*, never trusted to the LLM — an LLM-invented ``id`` or ``source``
would silently corrupt the knowledge graph. ``confidence`` is a constant
``medium`` because pages are LLM-synthesized (RAPTOR measured ~4% minor
hallucination in generated summaries; see ADR-006).
"""

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Protocol

from langchain_core.documents import Document
from langchain_ollama import ChatOllama

from app.core.config import settings
from app.services.ingestion import IngestService, chunk_documents

logger = logging.getLogger(__name__)

WIKI_PROMPT = """/no_think
You compile a private local wiki from the user's documents.
Use ONLY the provided document text. Do not add outside knowledge.

Write Markdown with these sections:
# <short title>
## Summary
## Key Facts
## Source References

Do not write a YAML frontmatter block — it is added automatically.

Document path: {file_path}
Document text:
{content}
"""

# LLM-synthesized content is never "high" confidence — see module docstring.
WIKI_PAGE_CONFIDENCE = "medium"

# Every wiki page path is ``wiki/<raw source path>``. The ``chunks`` table
# keeps typed columns only (no metadata blob, ADR-003), so this prefix is
# the durable record of which user document a page was compiled from;
# citations map it back with :func:`origin_of_wiki_path` (#157).
WIKI_PATH_PREFIX = "wiki/"
WIKI_INDEX_PATH = f"{WIKI_PATH_PREFIX}index.md"


def wiki_page_path(raw_source: str) -> str:
    """Return the stored path of the wiki page compiled from ``raw_source``."""
    return f"{WIKI_PATH_PREFIX}{raw_source}"


def origin_of_wiki_path(file_path: str) -> str | None:
    """Return the raw document a wiki page was compiled from, if it has one.

    Args:
        file_path: A stored chunk path such as ``wiki/projects/atlas.md``.

    Returns:
        The original path (``projects/atlas.md``), or ``None`` for the
        corpus index (built from every page, so no single origin) and for
        paths that are not wiki pages at all.
    """
    if file_path == WIKI_INDEX_PATH or not file_path.startswith(WIKI_PATH_PREFIX):
        return None
    return file_path[len(WIKI_PATH_PREFIX) :] or None


def okf_id(raw_source: str) -> str:
    """Derive a stable OKF entry id from a source path.

    ``about-me/bio.md`` → ``about-me-bio``. The extension is dropped and
    every non-alphanumeric run collapses to one hyphen, so ids are safe
    inside ``[[...]]`` links and as filenames.
    """
    stem = raw_source.rsplit(".", 1)[0] if "." in raw_source else raw_source
    slug = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-").lower()
    return slug or "entry"


def _okf_category(raw_source: str) -> str:
    """The top-level folder is the OKF category; root files are 'general'."""
    normalized = raw_source.replace("\\", "/")
    return normalized.split("/", 1)[0] if "/" in normalized else "general"


def _strip_llm_frontmatter(markdown: str) -> str:
    """Drop any frontmatter block the LLM emitted despite instructions."""
    if markdown.startswith("---"):
        parts = markdown.split("---", 2)
        if len(parts) == 3:
            return parts[2].lstrip("\n")
    return markdown


def _okf_page(raw_source: str, body: str, confidence: str) -> str:
    """Prepend the code-stamped OKF frontmatter to a page body."""
    frontmatter = (
        "---\n"
        f"id: {okf_id(raw_source)}\n"
        f"category: {_okf_category(raw_source)}\n"
        f"updated: {datetime.now(timezone.utc).isoformat()}\n"
        f"confidence: {confidence}\n"
        f"source: {raw_source}\n"
        "---\n\n"
    )
    return frontmatter + _strip_llm_frontmatter(body)


class WikiLLM(Protocol):
    """Minimal async LLM protocol used by `WikiCompiler`."""

    async def ainvoke(self, prompt: str) -> str:
        """Return Markdown wiki content for a prompt."""


class OllamaWikiLLM:
    """Local Ollama-backed wiki page generator."""

    async def ainvoke(self, prompt: str) -> str:
        """Call the configured local LLM with a deterministic temperature."""
        llm = ChatOllama(
            model=settings.llm_model,
            base_url=settings.ollama_base_url,
            temperature=0,
            # Without this Ollama uses its default size, which reloads the
            # model chat is using, and back again afterwards (#158).
            num_ctx=settings.llm_num_ctx,
            # Compile makes one call per source file, so hidden thinking
            # multiplies; the prompt's /no_think marker alone is ignored
            # by current Ollama (#155).
            reasoning=False,
        )
        response = await llm.ainvoke(prompt)
        return str(response.content).strip()


class WikiCompiler:
    """Generate and persist structured wiki pages from raw documents."""

    def __init__(self, llm: WikiLLM | None = None) -> None:
        self.llm = llm or OllamaWikiLLM()

    async def generate_pages(self, raw_docs: list[Document]) -> list[Document]:
        """Generate wiki page documents plus a stable corpus index page."""
        by_file: dict[str, list[Document]] = {}
        for doc in raw_docs:
            file_path = str(
                doc.metadata.get("file_path")
                or doc.metadata.get("source")
                or "unknown.md"
            )
            by_file.setdefault(file_path, []).append(doc)

        semaphore = asyncio.Semaphore(settings.wiki_compile_concurrency)

        async def generate_page(
            file_path: str, docs_for_file: list[Document]
        ) -> Document:
            full_content = "\n\n".join(doc.page_content for doc in docs_for_file)
            prompt = WIKI_PROMPT.format(
                file_path=file_path,
                content=full_content,
            )
            async with semaphore:
                markdown = await self.llm.ainvoke(prompt)
            return Document(
                page_content=_okf_page(file_path, markdown, WIKI_PAGE_CONFIDENCE),
                metadata={
                    "source": wiki_page_path(file_path),
                    "file_path": wiki_page_path(file_path),
                    "source_type": "wiki",
                    "namespace": "wiki",
                    "raw_source": file_path,
                },
            )

        results = await asyncio.gather(
            *(generate_page(file_path, docs) for file_path, docs in by_file.items()),
            return_exceptions=True,
        )
        pages: list[Document] = []
        for result in results:
            if isinstance(result, BaseException):
                logger.warning("skipping failed wiki page generation: %s", result)
                continue
            pages.append(result)
        pages.append(self._index_page(pages))
        return pages

    async def compile_and_store(self, raw_docs: list[Document]) -> dict:
        """Generate wiki pages, chunk/embed them, and store in pgvector."""
        pages = await self.generate_pages(raw_docs)
        chunks = chunk_documents(pages, source_type="wiki", namespace="wiki")
        result = await IngestService().ingest_documents(chunks, namespace="wiki")
        return {"status": "ok", "pages": len(pages), "chunks": result["chunks"]}

    @staticmethod
    def _index_page(pages: list[Document]) -> Document:
        """Build a deterministic OKF index page linking every entry.

        Links use the OKF ``[[id]]`` syntax with the source path beside
        each so both machines and humans can navigate. The index itself
        is deterministic, hence ``confidence: high``.
        """
        links = "\n".join(
            "- [[{id}]] — {source}".format(
                id=okf_id(str(page.metadata.get("raw_source", ""))),
                source=page.metadata.get("raw_source", page.metadata["file_path"]),
            )
            for page in pages
        )
        content = "# Corpus Index\n\n## Source Pages\n" + links
        return Document(
            page_content=_okf_page("index.md", content, confidence="high"),
            metadata={
                "source": WIKI_INDEX_PATH,
                "file_path": WIKI_INDEX_PATH,
                "source_type": "wiki",
                "namespace": "wiki",
            },
        )
