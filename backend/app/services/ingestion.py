"""Ingestion pipeline: chunking, embedding factory, and IngestService.

The end-to-end flow is:

    connector → chunk_documents → get_embeddings → IngestService.ingest_source
                                                   → pgvector

Re-indexing semantics: ``ingest_folder`` deletes every existing row for
each file it sees, then re-inserts the freshly chunked rows in a single
transaction. The whole operation is idempotent — running it twice on an
unchanged corpus yields the same row count and the same content. Phase 2
also stamps ``file_hash`` and ``namespace`` so raw and wiki rows can live
in the same table while future optimisations can skip unchanged files.

Progress reporting: ``ingest_folder`` accepts an optional callback that
fires after the connector scan and once per file as embeddings are
computed. ``app.main`` uses this to surface a percentage to the
frontend's polling loop. The embedding pass is the slow one (one Ollama
round-trip per file), so per-file granularity is what the user sees.
"""

import hashlib
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

from langchain_core.documents import Document
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import delete

from app.connectors.base import connector_from_source
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.chunk import ChunkRecord
from app.models.schemas import LocalSourceConfig, SourceConfig

# Progress callback signature: ``(file_path, files_done, files_total)``.
# When ``file_path`` is the literal string "scanned", this is the
# post-scan event and ``files_done`` is 0; otherwise it's a real path
# and ``files_done`` is 1..files_total.
ProgressCallback = Callable[[str, int, int], None]


def chunk_documents(
    documents: Iterable[Document],
    source_type: str = "local",
    namespace: str = "raw",
) -> list[Document]:
    """Split documents into chunks and enrich each chunk's metadata.

    The splitter uses ``settings.chunk_size`` and
    ``settings.chunk_overlap`` so chunking parameters are tunable from
    the env without touching code. Chunks are grouped by source file
    before numbering so ``chunk_index`` restarts at 0 for each file —
    important when re-ingesting, since otherwise indices would drift
    forever and never line up across runs.

    Args:
        documents: Iterable of LangChain ``Document`` objects, typically
            from a connector. Each must carry ``metadata["source"]``
            (the vault-relative path); the local-folder connector
            guarantees this.
        source_type: Connector identifier such as ``"local"`` or
            ``"google_drive"``. Stamped onto every chunk for future
            per-source filtering.

    Returns:
        A flat list of chunk ``Document``s, each enriched with
        ``file_path``, ``page_number`` (1-indexed), ``chunk_index``
        (0-indexed per file), ``indexed_at`` (UTC), and ``source_type``.
    """
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )
    # Single timestamp for the whole ingest run — all chunks from this
    # invocation share an ``indexed_at`` so the watcher can later compare
    # them as a group.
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
        file_hash = _hash_documents(docs_for_file)
        for doc in docs_for_file:
            # PyPDFLoader sets ``metadata["page"]`` as 0-indexed; convert
            # to 1-indexed for citation. Non-PDF loaders don't set it,
            # so default to page 1.
            page = doc.metadata.get("page")
            page_number = page + 1 if isinstance(page, int) else 1
            for chunk in splitter.split_documents([doc]):
                # Stamp the metadata that downstream code (ORM mapping,
                # citations) keys off. All five fields are required by
                # ``ChunkRecord``; missing any of them would raise on
                # insert.
                chunk.metadata["file_path"] = src
                chunk.metadata["page_number"] = page_number
                chunk.metadata["chunk_index"] = idx
                chunk.metadata["indexed_at"] = indexed_at
                chunk.metadata["source_type"] = source_type
                chunk.metadata["namespace"] = namespace
                chunk.metadata["file_hash"] = file_hash
                chunks.append(chunk)
                idx += 1
    return chunks


def _hash_documents(documents: Iterable[Document]) -> str:
    """Return a stable SHA-256 hash for one logical source file/page set."""
    digest = hashlib.sha256()
    for doc in documents:
        digest.update(doc.page_content.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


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


class IngestService:
    """End-to-end folder ingestion: connector → chunk → embed → pgvector."""

    async def ingest_folder(
        self,
        folder_path: Path | str,
        source_type: str = "local",
        progress: ProgressCallback | None = None,
    ) -> dict:
        """Re-ingest every supported file under ``folder_path``.

        The operation is one transaction at the database level — either
        every touched file's rows are atomically replaced, or none are.
        Partial progress (some files reindexed, some still stale) is
        impossible by construction.

        Args:
            folder_path: Absolute or relative path to the vault root.
            source_type: Connector identifier stamped onto chunk
                metadata. Defaults to ``"local"``.
            progress: Optional callback called once with
                ``(file_path="scanned", 0, total_files)`` after the
                connector scan, then once per file as that file's
                embeddings complete.

        Returns:
            ``{"status": "ok", "documents": <distinct files>,
            "chunks": <total rows written>}``.
        """
        source = LocalSourceConfig(folder_path=str(folder_path))
        return await self.ingest_source(
            source,
            source_type=source_type,
            progress=progress,
        )

    async def ingest_source(
        self,
        source: SourceConfig,
        source_type: str | None = None,
        namespace: str = "raw",
        progress: ProgressCallback | None = None,
    ) -> dict:
        """Re-ingest every supported document from a typed source config."""
        connector = connector_from_source(source)
        effective_source_type = source_type or source.type
        # Materialise the document stream — we need a count for progress
        # reporting and we'll iterate it more than once below.
        documents = list(connector.list_documents())
        chunks = chunk_documents(
            documents,
            source_type=effective_source_type,
            namespace=namespace,
        )
        return await self.ingest_documents(
            chunks,
            namespace=namespace,
            progress=progress,
        )

    async def ingest_documents(
        self,
        chunks: list[Document],
        namespace: str = "raw",
        progress: ProgressCallback | None = None,
    ) -> dict:
        """Embed and persist already-chunked documents in one namespace."""

        # Group chunks back by source file so we can embed per-file and
        # emit per-file progress. ``chunk_documents`` already groups
        # internally for ``chunk_index`` numbering, but it returns a flat
        # list; we re-group here.
        by_file: dict[str, list[Document]] = {}
        for chunk in chunks:
            by_file.setdefault(chunk.metadata["file_path"], []).append(chunk)

        total_files = len(by_file)
        # Post-scan event: tells the caller "we found N files" so the
        # progress bar can jump from 0 to 5% immediately.
        if progress is not None:
            progress("scanned", 0, total_files)

        # Empty workspace — nothing to do. Bail before the embedding
        # round-trip so we don't waste an Ollama call on zero inputs.
        if not chunks:
            return {"status": "ok", "documents": 0, "chunks": 0}

        embeddings = get_embeddings()
        # Service-level tests and scripts can call ingestion outside the
        # FastAPI lifespan, so bootstrap/upgrade the local schema here too.
        from app.core.database import init_db

        await init_db()

        # Embed per file rather than one giant batch. Slightly more
        # network round-trips, dramatically better progress reporting
        # (one event per file = the user sees the percentage climb).
        # At local single-user traffic this is the correct trade.
        embedded: list[tuple[Document, list[float]]] = []
        for done_idx, (file_path, file_chunks) in enumerate(by_file.items(), 1):
            vectors = embeddings.embed_documents(
                [c.page_content for c in file_chunks]
            )
            embedded.extend(zip(file_chunks, vectors))
            if progress is not None:
                progress(file_path, done_idx, total_files)

        file_paths = set(by_file.keys())

        # Single transaction: delete all rows for every touched file,
        # then insert the fresh ones. The IN-list is sized at most by
        # ``total_files`` (not by chunk count), and ``file_path`` is
        # btree-indexed, so the delete is cheap.
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await session.execute(
                    delete(ChunkRecord).where(
                        ChunkRecord.namespace == namespace,
                        ChunkRecord.file_path.in_(file_paths),
                    )
                )
                # ``add_all`` is a generator over (chunk, vector) pairs.
                # SQLAlchemy batches the INSERTs internally — no need to
                # chunk this ourselves at local project scale.
                session.add_all(
                    ChunkRecord(
                        file_path=chunk.metadata["file_path"],
                        page_number=chunk.metadata["page_number"],
                        chunk_index=chunk.metadata["chunk_index"],
                        source_type=chunk.metadata["source_type"],
                        namespace=chunk.metadata["namespace"],
                        file_hash=chunk.metadata["file_hash"],
                        indexed_at=chunk.metadata["indexed_at"],
                        content=chunk.page_content,
                        embedding=vector,
                    )
                    for chunk, vector in embedded
                )

        return {
            "status": "ok",
            "documents": len(file_paths),
            "chunks": len(chunks),
        }
