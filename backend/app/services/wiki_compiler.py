"""LLM Wiki compiler for Phase 2.

The compiler turns raw retrieved/source documents into structured
Markdown wiki pages, then stores those pages as `namespace="wiki"`
chunks. Generation is dependency-injected so tests use a fake LLM while
the app uses local Ollama.
"""

import asyncio
import logging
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

Document path: {file_path}
Document text:
{content}
"""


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
                page_content=markdown,
                metadata={
                    "source": f"wiki/{file_path}",
                    "file_path": f"wiki/{file_path}",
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
        """Build a deterministic index page linking every generated page."""
        links = "\n".join(
            f"- {page.metadata.get('raw_source', page.metadata['file_path'])}"
            for page in pages
        )
        content = "# Corpus Index\n\n## Source Pages\n" + links
        return Document(
            page_content=content,
            metadata={
                "source": "wiki/index.md",
                "file_path": "wiki/index.md",
                "source_type": "wiki",
                "namespace": "wiki",
            },
        )
