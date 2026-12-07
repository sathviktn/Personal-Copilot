"""Ingestion pipeline: chunking, embedding factory, and IngestService.

The end-to-end flow is:

    connector -> chunk_documents -> get_embeddings -> IngestService -> pgvector

Re-indexing semantics: local-folder ingest processes files independently.
For each successful file it deletes that file's existing rows in the target
namespace and inserts freshly chunked rows in one transaction. A corrupt file
is reported as a failed artifact instead of aborting the whole folder.

Phase 2 also stamps ``file_hash`` and ``namespace`` so raw and wiki rows can
live in the same table while future optimisations can skip unchanged files.

Ownership (#175): a file's rows are replaced or deleted only within its
owner, ``source_id`` (NULL for one-off ``/ingest`` folders and uploads), so
two sources that both hold ``notes.md`` never overwrite each other. A file
that can no longer be read or parsed loses its old rows. Removing files
that left the folder altogether is :mod:`app.services.reconcile`'s job; a
source sync lists the folder strictly (``present`` in the result) so the
caller can reconcile against it.

Contextual retrieval (#169): with ``CONTEXTUAL_RETRIEVAL_ENABLED`` on, each
raw chunk gets a situating line from :mod:`app.services.chunk_context`
(one model call per batch of a document's chunks). The line is stored in
``chunks.context`` and embedded in front of the chunk; ``content`` stays the
original text. Wiki rows never get one, and a model failure only means plain
chunks for that document.
"""

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar
from uuid import UUID

from langchain_core.documents import Document
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError

from app.connectors.base import AsyncSourceConnector, connector_from_source
from app.connectors.local_folder import LocalFolderConnector
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.chunk import ChunkRecord
from app.models.schemas import LocalSourceConfig, SourceConfig
from app.services import chunk_context
from app.services.reconcile import forget_orphan_wiki_pages

logger = logging.getLogger(__name__)

# Progress callback signature: ``(file_path, files_done, files_total)``.
# When ``file_path`` is the literal string "scanned", this is the
# post-scan event and ``files_done`` is 0; otherwise it's a real path
# and ``files_done`` is 1..files_total.
ProgressCallback = Callable[[str, int, int], None]
EMBEDDING_BATCH_SIZE = 32

# Item type for _gather_with_progress (a Path or a (file_path, chunks) pair).
T = TypeVar("T")


def _sanitize_chunk_text(text: str) -> str:
    """Remove characters that PostgreSQL text columns cannot store."""
    return text.replace("\x00", "")


def chunk_documents(
    documents: Iterable[Document],
    source_type: str = "local",
    namespace: str = "raw",
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> list[Document]:
    """Split documents into chunks and enrich each chunk's metadata.

    Args:
        documents: Source documents with ``metadata["source"]`` set.
        source_type: Connector identifier stamped onto every chunk.
        namespace: Retrieval namespace, typically ``"raw"`` or ``"wiki"``.
        chunk_size: Optional per-request Character budget per chunk.
        chunk_overlap: Optional per-request chunk overlap.

    Returns:
        A flat list of enriched chunk ``Document`` objects.
    """
    splitter = _make_splitter(chunk_size, chunk_overlap)
    indexed_at = datetime.now(timezone.utc)
    chunks: list[Document] = []
    for src, docs_for_file in _group_by_source(documents).items():
        chunks.extend(
            _chunk_file(
                splitter, src, docs_for_file, indexed_at, source_type, namespace
            )
        )
    return chunks


def _make_splitter(
    chunk_size: int | None, chunk_overlap: int | None
) -> RecursiveCharacterTextSplitter:
    """Build the splitter, falling back to configured sizes; reject bad windows."""
    effective_size = chunk_size if chunk_size is not None else settings.chunk_size
    effective_overlap = (
        chunk_overlap if chunk_overlap is not None else settings.chunk_overlap
    )
    if effective_overlap >= effective_size:
        raise ValueError("chunk_overlap must be smaller than chunk_size")
    return RecursiveCharacterTextSplitter(
        chunk_size=effective_size,
        chunk_overlap=effective_overlap,
    )


def _group_by_source(documents: Iterable[Document]) -> dict[str, list[Document]]:
    """Group loader output by ``metadata["source"]``, preserving order.

    PDF loaders emit one document per page; grouping lets ``chunk_index``
    run continuously across a file's pages and restart per file.
    """
    by_file: dict[str, list[Document]] = {}
    for doc in documents:
        src = doc.metadata.get("source", "unknown")
        by_file.setdefault(src, []).append(doc)
    return by_file


def _chunk_file(
    splitter: RecursiveCharacterTextSplitter,
    src: str,
    docs_for_file: list[Document],
    indexed_at: datetime,
    source_type: str,
    namespace: str,
) -> list[Document]:
    """Split one file's documents and stamp per-chunk metadata."""
    file_hash = _hash_documents(docs_for_file)
    chunks: list[Document] = []
    for doc in docs_for_file:
        page = doc.metadata.get("page")
        # Loaders use 0-based ``page``; citations show 1-based page numbers.
        page_number = page + 1 if isinstance(page, int) else 1
        for chunk in splitter.split_documents([doc]):
            chunk.page_content = _sanitize_chunk_text(chunk.page_content)
            chunk.metadata["file_path"] = src
            chunk.metadata["page_number"] = page_number
            chunk.metadata["chunk_index"] = len(chunks)
            chunk.metadata["indexed_at"] = indexed_at
            chunk.metadata["source_type"] = source_type
            chunk.metadata["namespace"] = namespace
            chunk.metadata["file_hash"] = file_hash
            chunks.append(chunk)
    return chunks


def _hash_documents(documents: Iterable[Document]) -> str:
    """Return a stable SHA-256 hash for one logical source file/page set."""
    digest = hashlib.sha256()
    for doc in documents:
        digest.update(doc.page_content.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def get_embeddings() -> OllamaEmbeddings:
    """Return a configured Ollama embeddings client."""
    return OllamaEmbeddings(
        model=settings.embed_model,
        base_url=settings.ollama_base_url,
    )


async def _embed_chunks_batched(
    chunks: list[Document],
    embeddings: OllamaEmbeddings,
    batch_size: int = EMBEDDING_BATCH_SIZE,
) -> list[list[float]]:
    """Embed chunks in bounded batches so large PDFs do not overwhelm Ollama.

    A chunk with a situating line (#169) is embedded as line + text.
    """
    vectors: list[list[float]] = []
    for index in range(0, len(chunks), batch_size):
        batch = chunks[index : index + batch_size]
        batch_vectors = await embeddings.aembed_documents(
            [
                chunk_context.retrieval_text(
                    chunk.page_content, chunk.metadata.get("context")
                )
                for chunk in batch
            ]
        )
        vectors.extend(batch_vectors)
    return vectors


async def _add_context_lines(
    file_path: str, document_text: str, chunks: list[Document], namespace: str
) -> None:
    """Put a situating line in each raw chunk's ``metadata["context"]`` (#169).

    No-op unless ``CONTEXTUAL_RETRIEVAL_ENABLED`` is on and the rows are raw:
    wiki pages are already synthesised, self-describing text. A failed model
    call leaves every chunk of the file without a line (plain chunks).
    """
    if not (settings.contextual_retrieval_enabled and namespace == "raw" and chunks):
        return
    lines = await chunk_context.situate_chunks(
        file_path,
        document_text,
        [chunk.page_content for chunk in chunks],
        chunk_context.get_context_llm(),
    )
    for chunk, line in zip(chunks, lines, strict=True):
        chunk.metadata["context"] = line


async def _bootstrap_schema() -> None:
    """Upgrade the schema before writing.

    Service-level tests and scripts call ingestion outside the FastAPI
    lifespan, so ingestion bootstraps/upgrades the local schema itself.
    Imported lazily so this module stays importable without a database.
    """
    from app.core.database import init_db

    await init_db()


async def _gather_with_progress(
    items: Sequence[T],
    worker: Callable[[T], Awaitable[dict]],
    progress: ProgressCallback | None,
    total: int,
) -> list[dict]:
    """Run ``worker`` over ``items`` with bounded concurrency and progress.

    At most ``INGEST_CONCURRENCY`` workers run at once. After each one
    finishes, ``progress(result["file_path"], done, total)`` fires with a
    monotonically increasing ``done`` (safe without a lock: the increment
    and read happen with no ``await`` between them on one event loop).
    """
    semaphore = asyncio.Semaphore(settings.ingest_concurrency)
    completed = 0

    async def run(item: T) -> dict:
        nonlocal completed
        async with semaphore:
            result = await worker(item)
        completed += 1
        if progress is not None:
            progress(result["file_path"], completed, total)
        return result

    return list(await asyncio.gather(*(run(item) for item in items)))


def _file_result(file_path: str, chunks: int = 0, error: str | None = None) -> dict:
    """Per-file outcome row: ``ingested`` unless an ``error`` is given."""
    return {
        "file_path": file_path,
        "status": "failed" if error is not None else "ingested",
        "chunks": chunks,
        "error": error,
    }


# Why a scanned file was not read (#259). Shown to the user as-is.
LINK_OUTSIDE_FOLDER = "link points outside the folder"


def _skipped_result(file_path: str) -> dict:
    """Per-file outcome row for a file deliberately not read.

    ``file_path`` is the name as found in the folder, never the link's
    target, so no host path outside the folder is ever reported or stored.
    """
    return {
        "file_path": file_path,
        "status": "skipped",
        "chunks": 0,
        "error": LINK_OUTSIDE_FOLDER,
    }


def _owned_by(source_id: UUID | None) -> Any:
    """WHERE clause for rows owned by ``source_id`` (NULL = no source)."""
    if source_id is None:
        return ChunkRecord.source_id.is_(None)
    return ChunkRecord.source_id == source_id


def _summarize_file_results(file_results: list[dict]) -> dict:
    """Fold per-file results into the service's ``{status, documents, ...}``."""
    ingested = [item for item in file_results if item["status"] == "ingested"]
    return {
        "status": "ok" if len(ingested) == len(file_results) else "partial",
        "documents": len(ingested),
        "chunks": sum(item["chunks"] for item in ingested),
        "files": file_results,
    }


class IngestService:
    """End-to-end source ingestion: connector -> chunk -> embed -> pgvector."""

    @staticmethod
    def _relative_path(root_path: Path, file_path: Path) -> str:
        """Return the source-relative path stored in chunk metadata."""
        return file_path.resolve().relative_to(root_path.resolve()).as_posix()

    async def _ingest_file(
        self,
        file_path: Path,
        connector: LocalFolderConnector,
        embeddings: OllamaEmbeddings,
        source_type: str,
        namespace: str = "raw",
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        source_id: UUID | None = None,
    ) -> dict:
        """Load, chunk, embed, and store one local file.

        A symlink resolving outside the folder is skipped unread (#259):
        reported by its name in the folder, never by its target.
        """
        relative_path = connector.relative_inside(file_path)
        if relative_path is None:
            logger.warning("skipped link outside its folder: %s", file_path)
            return _skipped_result(connector.display_name(file_path))
        return await self._load_and_store(
            file_path,
            relative_path,
            connector,
            embeddings,
            (source_type, namespace, source_id),
            (chunk_size, chunk_overlap),
        )

    async def _load_and_store(
        self,
        file_path: Path,
        relative_path: str,
        connector: LocalFolderConnector,
        embeddings: OllamaEmbeddings,
        owner: tuple[str, str, UUID | None],
        sizes: tuple[int | None, int | None],
    ) -> dict:
        """Read one file inside the folder and replace its chunks.

        A file that is on disk but can no longer be read or parsed loses
        its old chunks (#175): its previous text must not stay answerable.
        The failure is still reported, so the source shows an error.

        Args:
            owner: ``(source_type, namespace, source_id)`` of the rows.
            sizes: ``(chunk_size, chunk_overlap)``; ``None`` = configured.
        """
        try:
            documents = await asyncio.to_thread(connector.load_file, file_path)
        except Exception as exc:
            logger.exception("failed to read file %s", relative_path)
            await self._forget_unreadable(relative_path, *owner)
            return _file_result(relative_path, error=str(exc))
        try:
            stored = await self._store_documents(
                relative_path, documents, embeddings, owner, sizes
            )
        except Exception as exc:
            # Embedding/DB failures keep the previous rows: likely transient.
            logger.exception("failed to ingest file %s", relative_path)
            return _file_result(relative_path, error=str(exc))
        logger.info("ingested file %s with %s chunks", relative_path, stored)
        return _file_result(relative_path, chunks=stored)

    async def _store_documents(
        self,
        relative_path: str,
        documents: list[Document],
        embeddings: OllamaEmbeddings,
        target: tuple[str, str, UUID | None],
        window: tuple[int | None, int | None],
    ) -> int:
        """Chunk, embed and replace one loaded file's rows.

        Args:
            target: ``(source_type, namespace, source_id)`` the rows belong to.
            window: ``(chunk_size, chunk_overlap)`` overrides, or ``None``.

        Returns:
            How many chunks were stored (0 for an emptied file, whose old
            rows are still replaced, i.e. removed).
        """
        source_type, namespace, source_id = target
        chunks = chunk_documents(
            documents,
            source_type=source_type,
            namespace=namespace,
            chunk_size=window[0],
            chunk_overlap=window[1],
        )
        document_text = "\n\n".join(doc.page_content for doc in documents)
        await _add_context_lines(relative_path, document_text, chunks, namespace)
        vectors = await _embed_chunks_batched(chunks, embeddings) if chunks else []
        await self._replace_file_chunks(
            relative_path, namespace, source_type, chunks, vectors, source_id
        )
        return len(chunks)

    async def _forget_unreadable(
        self,
        relative_path: str,
        source_type: str,
        namespace: str,
        source_id: UUID | None,
    ) -> None:
        """Delete an unparseable file's old rows; log (never raise) on failure."""
        try:
            await self.delete_file_chunks(
                relative_path, source_type, namespace, source_id=source_id
            )
        except (SQLAlchemyError, OSError):
            logger.exception("could not drop old chunks of %s", relative_path)

    async def _replace_file_chunks(
        self,
        relative_path: str,
        namespace: str,
        source_type: str,
        chunks: list[Document],
        vectors: list[list[float]],
        source_id: UUID | None = None,
    ) -> None:
        """Atomically replace one file's rows in one namespace and owner."""
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await session.execute(
                    delete(ChunkRecord).where(
                        ChunkRecord.namespace == namespace,
                        ChunkRecord.file_path == relative_path,
                        ChunkRecord.source_type == source_type,
                        _owned_by(source_id),
                    )
                )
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
                        context=chunk.metadata.get("context"),
                        embedding=vector,
                        source_id=source_id,
                    )
                    for chunk, vector in zip(chunks, vectors, strict=True)
                )

    async def delete_file_chunks(
        self,
        relative_path: str,
        source_type: str,
        namespace: str = "raw",
        source_id: UUID | None = None,
    ) -> None:
        """Delete one file's chunks (one namespace and owner).

        Deleting raw rows also drops the wiki page compiled from that file
        once no source holds it any more (#175, #103), in one transaction.
        """
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await session.execute(
                    delete(ChunkRecord).where(
                        ChunkRecord.namespace == namespace,
                        ChunkRecord.file_path == relative_path,
                        ChunkRecord.source_type == source_type,
                        _owned_by(source_id),
                    )
                )
                if namespace == "raw":
                    await forget_orphan_wiki_pages(session)

    async def ingest_local_path(
        self,
        folder_path: Path | str,
        file_path: Path | str,
        namespace: str = "raw",
        source_id: UUID | None = None,
    ) -> dict:
        """Re-index one supported file under an existing local folder."""
        root_path = Path(folder_path)
        target_path = Path(file_path)
        connector = LocalFolderConnector(root_path=root_path)
        embeddings = get_embeddings()
        return await self._ingest_file(
            file_path=target_path,
            connector=connector,
            embeddings=embeddings,
            source_type="local",
            namespace=namespace,
            source_id=source_id,
        )

    async def delete_local_path(
        self,
        folder_path: Path | str,
        file_path: Path | str,
        namespace: str = "raw",
        source_id: UUID | None = None,
    ) -> None:
        """Delete one local file's chunks after the source file was removed."""
        root_path = Path(folder_path)
        target_path = Path(file_path)
        relative_path = self._relative_path(root_path, target_path)
        await self.delete_file_chunks(
            relative_path=relative_path,
            source_type="local",
            namespace=namespace,
            source_id=source_id,
        )

    async def ingest_folder(
        self,
        folder_path: Path | str,
        source_type: str = "local",
        progress: ProgressCallback | None = None,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        namespace: str = "raw",
        source_id: UUID | None = None,
    ) -> dict:
        """Re-ingest every supported local file under ``folder_path``.

        The result's ``present`` lists every ingestible file found, so a
        source sync can reconcile against it (#175).
        """
        connector = LocalFolderConnector(root_path=Path(folder_path))
        files, present = await self._scan_folder(connector, source_id, progress)
        total_files = len(files)
        if not files:
            return _summarize_file_results([]) | {"present": present}

        await _bootstrap_schema()
        embeddings = get_embeddings()

        async def ingest_one(file_path: Path) -> dict:
            return await self._ingest_file(
                file_path=file_path,
                connector=connector,
                embeddings=embeddings,
                source_type=source_type,
                namespace=namespace,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                source_id=source_id,
            )

        file_results = await _gather_with_progress(
            files, ingest_one, progress, total_files
        )
        return _summarize_file_results(file_results) | {"present": present}

    async def _scan_folder(
        self,
        connector: LocalFolderConnector,
        source_id: UUID | None,
        progress: ProgressCallback | None,
    ) -> tuple[list[Path], list[str]]:
        """List a folder's ingestible files and their source-relative paths.

        For a source (``source_id`` set) the walk is strict: a folder in the
        tree that cannot be read raises, so the sync fails and reconciles
        nothing, instead of treating its files as deleted (#175).
        """
        files = await asyncio.to_thread(
            list, connector.iter_supported_files(strict=source_id is not None)
        )
        if progress is not None:
            progress("scanned", 0, len(files))
        # Outward links stay in ``files`` (each is reported as skipped) but
        # are not "present": they are never indexed under this source (#259).
        relative = (connector.relative_inside(f) for f in files)
        present = [path for path in relative if path is not None]
        return files, present

    async def ingest_source(
        self,
        source: SourceConfig,
        source_type: str | None = None,
        namespace: str = "raw",
        progress: ProgressCallback | None = None,
        source_id: UUID | None = None,
    ) -> dict:
        """Re-ingest every supported document from a typed source config."""
        effective_source_type = source_type or source.type
        if isinstance(source, LocalSourceConfig):
            return await self.ingest_folder(
                source.folder_path,
                source_type=effective_source_type,
                namespace=namespace,
                progress=progress,
                source_id=source_id,
            )

        connector = connector_from_source(source)
        if isinstance(connector, AsyncSourceConnector):
            documents = await connector.alist_documents()
        else:
            documents = await asyncio.to_thread(list, connector.list_documents())
        chunks = chunk_documents(
            documents,
            source_type=effective_source_type,
            namespace=namespace,
        )
        return await self.ingest_documents(
            chunks,
            namespace=namespace,
            progress=progress,
            source_id=source_id,
        )

    async def ingest_documents(
        self,
        chunks: list[Document],
        namespace: str = "raw",
        progress: ProgressCallback | None = None,
        source_id: UUID | None = None,
    ) -> dict:
        """Embed and persist already-chunked documents in one namespace."""
        by_file: dict[str, list[Document]] = {}
        for chunk in chunks:
            by_file.setdefault(chunk.metadata["file_path"], []).append(chunk)

        total_files = len(by_file)
        if progress is not None:
            progress("scanned", 0, total_files)
        if not chunks:
            return _summarize_file_results([])

        await _bootstrap_schema()
        embeddings = get_embeddings()

        async def ingest_one(item: tuple[str, list[Document]]) -> dict:
            file_path, file_chunks = item
            return await self._ingest_prepared_file(
                file_path, file_chunks, embeddings, namespace, source_id
            )

        file_results = await _gather_with_progress(
            list(by_file.items()), ingest_one, progress, total_files
        )
        # No ``present``: connectors behind this path (Google Drive) skip
        # folders they fail to list, so "not listed" is not "deleted" (#175).
        return _summarize_file_results(file_results)

    async def _ingest_prepared_file(
        self,
        file_path: str,
        file_chunks: list[Document],
        embeddings: OllamaEmbeddings,
        namespace: str,
        source_id: UUID | None,
    ) -> dict:
        """Embed and persist one already-chunked file; report, never raise."""
        try:
            # Connector-chunked files have no whole document here, so the
            # joined chunks stand in for it (overlap repeats a little text).
            document_text = "\n\n".join(c.page_content for c in file_chunks)
            await _add_context_lines(file_path, document_text, file_chunks, namespace)
            vectors = await _embed_chunks_batched(file_chunks, embeddings)
            await self._replace_file_chunks(
                relative_path=file_path,
                namespace=namespace,
                source_type=file_chunks[0].metadata["source_type"],
                chunks=file_chunks,
                vectors=vectors,
                source_id=source_id,
            )
        except Exception as exc:
            logger.exception("failed to ingest prepared chunks for %s", file_path)
            return _file_result(file_path, error=str(exc))
        return _file_result(file_path, chunks=len(file_chunks))
