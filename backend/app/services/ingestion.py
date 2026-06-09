"""Ingestion pipeline: chunking, embedding factory, and IngestService.

The end-to-end flow is:

    connector → chunk_documents → get_embeddings → IngestService.ingest_folder
                                                   → pgvector

Re-indexing semantics: ``ingest_folder`` deletes every existing row for
each file it sees, then re-inserts the freshly chunked rows in a single
transaction. The whole operation is idempotent — running it twice on an
unchanged corpus yields the same row count and the same content. The
"compute the hash and skip unchanged files" optimisation is deliberately
deferred to Phase 2; it needs a ``file_hash`` column on ``ChunkRecord``
that Phase 1 doesn't ship.

Progress reporting: ``ingest_folder`` accepts an optional callback that
fires after the connector scan and once per file as embeddings are
computed. ``app.main`` uses this to surface a percentage to the
frontend's polling loop. The embedding pass is the slow one (one Ollama
round-trip per file), so per-file granularity is what the user sees.
"""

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

# Progress callback signature: ``(file_path, files_done, files_total)``.
# When ``file_path`` is the literal string "scanned", this is the
# post-scan event and ``files_done`` is 0; otherwise it's a real path
# and ``files_done`` is 1..files_total.
ProgressCallback = Callable[[str, int, int], None]


def chunk_documents(
    documents: Iterable[Document],
    source_type: str = "local",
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
        source_type: One of ``"local"`` / ``"drive"`` / ``"slack"``.
            Stamped onto every chunk for future per-source filtering.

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
            source_type: ``"local"`` for now.
            progress: Optional callback called once with
                ``(file_path="scanned", 0, total_files)`` after the
                connector scan, then once per file as that file's
                embeddings complete.

        Returns:
            ``{"status": "ok", "documents": <distinct files>,
            "chunks": <total rows written>}``.
        """
        connector = LocalFolderConnector(root_path=Path(folder_path))
        # Materialise the document stream — we need a count for progress
        # reporting and we'll iterate it more than once below.
        documents = list(connector.list_documents())
        chunks = chunk_documents(documents, source_type=source_type)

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

        # Embed per file rather than one giant batch. Slightly more
        # network round-trips, dramatically better progress reporting
        # (one event per file = the user sees the percentage climb).
        # At Phase 1 traffic this is the correct trade.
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
                        ChunkRecord.file_path.in_(file_paths)
                    )
                )
                # ``add_all`` is a generator over (chunk, vector) pairs.
                # SQLAlchemy batches the INSERTs internally — no need to
                # chunk this ourselves at Phase 1 scale.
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
                    for chunk, vector in embedded
                )

        return {
            "status": "ok",
            "documents": len(file_paths),
            "chunks": len(chunks),
        }
