"""Ingestion pipeline: chunking, embedding factory, and IngestService.

The end-to-end flow is:

    connector → chunk_documents → get_embeddings → IngestService.ingest_folder
                                                   → pgvector

Re-indexing semantics: ``ingest_folder`` processes files independently.
For each successful file it deletes that file's existing rows and inserts
the freshly chunked rows in one transaction. The whole folder operation
is idempotent for successful files, while corrupt files are skipped and
reported instead of aborting the folder. The "compute the hash and skip
unchanged files" optimisation is deliberately deferred to Phase 2; it
needs a ``file_hash`` column on ``ChunkRecord`` that Phase 1 doesn't ship.

Progress reporting: ``ingest_folder`` accepts an optional callback that
fires after the connector scan and once per file as embeddings are
computed. ``app.main`` uses this to surface a percentage to the
frontend's polling loop. The embedding pass is the slow one (one Ollama
round-trip per file), so per-file granularity is what the user sees.
"""

import asyncio
import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

from langchain_core.documents import Document
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import delete

from app.connectors.local_folder import LocalFolderConnector
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.chunk import ChunkRecord

logger = logging.getLogger(__name__)

# Progress callback signature: ``(file_path, files_done, files_total)``.
# When ``file_path`` is the literal string "scanned", this is the
# post-scan event and ``files_done`` is 0; otherwise it's a real path
# and ``files_done`` is 1..files_total.
ProgressCallback = Callable[[str, int, int], None]
EMBEDDING_BATCH_SIZE = 32


def _sanitize_chunk_text(text: str) -> str:
    """Remove characters that PostgreSQL text columns cannot store.

    PDF extraction can emit embedded NUL bytes from malformed streams or
    copied binary separators. PostgreSQL rejects NUL in both ``TEXT`` and
    ``VARCHAR`` with ``CharacterNotInRepertoireError``, so strip it before
    the text reaches embedding or insertion.
    """
    return text.replace("\x00", "")


def chunk_documents(
    documents: Iterable[Document],
    source_type: str = "local",
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> list[Document]:
    """Split documents into chunks and enrich each chunk's metadata.

    Chunking parameters fall back to ``settings`` when not provided so
    callers that don't care about tuning (e.g. tests) stay simple.
    Per-request overrides let the frontend pass user-configured values
    from the Settings page without restarting the server.

    Args:
        documents: Iterable of LangChain ``Document`` objects, typically
            from a connector. Each must carry ``metadata["source"]``
            (the vault-relative path); the local-folder connector
            guarantees this.
        source_type: One of ``"local"`` / ``"drive"`` / ``"slack"``.
            Stamped onto every chunk for future per-source filtering.
        chunk_size: Character budget per chunk. Overrides ``settings.chunk_size``
            when provided; LangChain's splitter uses ``len`` by default.
        chunk_overlap: Character overlap between adjacent chunks. Overrides
            ``settings.chunk_overlap`` when provided.

    Returns:
        A flat list of chunk ``Document``s, each enriched with
        ``file_path``, ``page_number`` (1-indexed), ``chunk_index``
        (0-indexed per file), ``indexed_at`` (UTC), and ``source_type``.
    """
    effective_size = chunk_size if chunk_size is not None else settings.chunk_size
    effective_overlap = (
        chunk_overlap if chunk_overlap is not None else settings.chunk_overlap
    )
    if effective_overlap >= effective_size:
        raise ValueError("chunk_overlap must be smaller than chunk_size")
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=effective_size,
        chunk_overlap=effective_overlap,
    )
    # Single timestamp for the whole ingest run — all chunks from this
    # invocation share an ``indexed_at`` so the watchdog can later
    # compare them as a group.
    indexed_at = datetime.now(timezone.utc)

    # Group by source file. The local-folder connector emits multiple
    # ``Document``s per file for PDFs (one per page), so we can't just
    # number chunks in iteration order — we need per-file numbering.
    by_file: dict[str, list[Document]] = {}
    for doc in documents:
        src = doc.metadata.get("source", "unknown")
        by_file.setdefault(src, []).append(doc)

    chunks: list[Document] = []
    for src, docs_for_file in by_file.items():
        idx = 0
        for doc in docs_for_file:
            # PyPDFLoader sets ``metadata["page"]`` as 0-indexed; convert
            # to 1-indexed for citation. Non-PDF loaders don't set it,
            # so default to page 1.
            page = doc.metadata.get("page")
            page_number = page + 1 if isinstance(page, int) else 1
            for chunk in splitter.split_documents([doc]):
                chunk.page_content = _sanitize_chunk_text(chunk.page_content)
                # Stamp the metadata that downstream code (ORM mapping,
                # citations) keys off. All five fields are required by
                # ``ChunkRecord``; missing any of them would raise on
                # insert.
                chunk.metadata["file_path"] = src
                chunk.metadata["page_number"] = page_number
                chunk.metadata["chunk_index"] = idx
                chunk.metadata["indexed_at"] = indexed_at
                chunk.metadata["source_type"] = source_type
                chunks.append(chunk)
                idx += 1
    return chunks


def get_embeddings() -> OllamaEmbeddings:
    """Return a configured Ollama embeddings client.

    The same factory is used for *both* document embedding (during
    ingest) and query embedding (during retrieval). They MUST share a
    model — query vectors and stored vectors must come from the same
    embedding model or the cosine distances are meaningless.
    """
    return OllamaEmbeddings(
        model=settings.embed_model,
        base_url=settings.ollama_base_url,
    )


async def _embed_chunks_batched(
    chunks: list[Document],
    embeddings: OllamaEmbeddings,
    batch_size: int = EMBEDDING_BATCH_SIZE,
) -> list[list[float]]:
    """Embed chunks in bounded batches so large PDFs do not overwhelm Ollama."""
    vectors: list[list[float]] = []
    for index in range(0, len(chunks), batch_size):
        batch = chunks[index : index + batch_size]
        batch_vectors = await embeddings.aembed_documents(
            [chunk.page_content for chunk in batch]
        )
        vectors.extend(batch_vectors)
    return vectors


class IngestService:
    """End-to-end folder ingestion: connector → chunk → embed → pgvector."""

    async def _ingest_file(
        self,
        file_path: Path,
        connector: LocalFolderConnector,
        embeddings: OllamaEmbeddings,
        source_type: str,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
    ) -> dict:
        """Load, chunk, embed, and store one file.

        Keeping each file isolated lets the UI show a useful artifact
        list: one bad PDF should produce a red row for that file, not
        fail the whole folder and hide which file caused the problem.
        """
        relative_path = file_path.relative_to(connector.root_path).as_posix()
        try:
            documents = await asyncio.to_thread(connector.load_file, file_path)
            chunks = chunk_documents(
                documents,
                source_type=source_type,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            if not chunks:
                async with AsyncSessionLocal() as session:
                    async with session.begin():
                        await session.execute(
                            delete(ChunkRecord).where(
                                ChunkRecord.file_path == relative_path
                            )
                        )
                return {
                    "file_path": relative_path,
                    "status": "ingested",
                    "chunks": 0,
                    "error": None,
                }
            vectors = await _embed_chunks_batched(chunks, embeddings)
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await session.execute(
                        delete(ChunkRecord).where(
                            ChunkRecord.file_path == relative_path
                        )
                    )
                    session.add_all(
                        ChunkRecord(
                            file_path=chunk.metadata["file_path"],
                            page_number=chunk.metadata["page_number"],
                            chunk_index=chunk.metadata["chunk_index"],
                            source_type=chunk.metadata["source_type"],
                            indexed_at=chunk.metadata["indexed_at"],
                            content=chunk.page_content,
                            embedding=vector,
                        )
                        for chunk, vector in zip(chunks, vectors, strict=True)
                    )
            logger.info(
                "ingested file %s with %s chunks", relative_path, len(chunks)
            )
            return {
                "file_path": relative_path,
                "status": "ingested",
                "chunks": len(chunks),
                "error": None,
            }
        except Exception as exc:
            logger.exception("failed to ingest file %s", relative_path)
            return {
                "file_path": relative_path,
                "status": "failed",
                "chunks": 0,
                "error": str(exc),
            }

    async def ingest_folder(
        self,
        folder_path: Path | str,
        source_type: str = "local",
        progress: ProgressCallback | None = None,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
    ) -> dict:
        """Re-ingest every supported file under ``folder_path``.

        Each file is loaded, chunked, embedded, and written independently.
        A bad PDF or loader failure returns a failed file artifact and the
        next file continues. Within a successful file, its old rows are
        deleted and fresh rows are inserted in one transaction.

        Args:
            folder_path: Absolute or relative path to the vault root.
            source_type: ``"local"`` for now.
            progress: Optional callback called once with
                ``(file_path="scanned", 0, total_files)`` after the
                connector scan, then once per file as that file's
                embeddings complete.
            chunk_size: Per-request override for character budget per chunk.
                Falls back to ``settings.chunk_size`` when ``None``.
            chunk_overlap: Per-request override for chunk overlap.
                Falls back to ``settings.chunk_overlap`` when ``None``.

        Returns:
            ``{"status": "ok"|"partial", "documents": <successful files>,
            "chunks": <total rows written>, "files": [...]}``.
        """
        connector = LocalFolderConnector(root_path=Path(folder_path))
        files = await asyncio.to_thread(list, connector.iter_supported_files())
        total_files = len(files)
        # Post-scan event: tells the caller "we found N files" so the
        # progress bar can jump from 0 to 5% immediately.
        if progress is not None:
            progress("scanned", 0, total_files)

        # Empty workspace — nothing to do. Bail before the embedding
        # round-trip so we don't waste an Ollama call on zero inputs.
        if not files:
            return {"status": "ok", "documents": 0, "chunks": 0, "files": []}

        embeddings = get_embeddings()
        semaphore = asyncio.Semaphore(settings.ingest_concurrency)
        counter_lock = asyncio.Lock()
        completed_count = 0

        async def ingest_with_limit(file_path: Path) -> dict:
            """Ingest one file while respecting the folder-level concurrency cap."""
            nonlocal completed_count
            async with semaphore:
                result = await self._ingest_file(
                    file_path=file_path,
                    connector=connector,
                    embeddings=embeddings,
                    source_type=source_type,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                )
            async with counter_lock:
                completed_count += 1
                done_idx = completed_count
            if progress is not None:
                progress(result["file_path"], done_idx, total_files)
            return result

        file_results = await asyncio.gather(
            *(ingest_with_limit(file_path) for file_path in files)
        )

        ingested = [item for item in file_results if item["status"] == "ingested"]
        status = "ok" if len(ingested) == len(file_results) else "partial"
        return {
            "status": status,
            "documents": len(ingested),
            "chunks": sum(item["chunks"] for item in ingested),
            "files": file_results,
        }
