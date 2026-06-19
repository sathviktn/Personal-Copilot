"""pgvector-backed retrieval over the ``ChunkRecord`` table.

Given a natural-language question, this service:

1. Embeds the question with the same Ollama model used at ingest time
   (via the shared :func:`get_embeddings` factory — see ADR-004 on why
   query and document embeddings MUST come from the same model).
2. Runs a cosine-distance ``ORDER BY embedding <=> :q LIMIT k`` against
   the ``chunks`` table.
3. Returns the top-k rows as LangChain ``Document`` objects with
   citation metadata attached.

The query is hand-rolled SQLAlchemy rather than a LangChain ``PGVector``
wrapper — see ADR-003 for the full reasoning. The short version is that
the wrapper would force the langchain_pg_embedding schema and turn our
typed metadata columns into a JSONB blob, killing the btree index on
``file_path`` and the cheap per-file deletes that depend on it.

Cosine *distance* in pgvector is what the ``<=>`` operator returns,
lower-is-better. The frontend wants similarity (higher-is-better), so
we compute ``score = 1 - distance``. Values land in ``[-1, 1]`` with 1
meaning identical and 0 meaning orthogonal.
"""

import asyncio
from collections.abc import Iterable
from typing import Any
from weakref import WeakKeyDictionary

from langchain_core.documents import Document
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.chunk import ChunkRecord
from app.services.ingestion import get_embeddings

_embeddings_cache: WeakKeyDictionary[asyncio.AbstractEventLoop, Any] = (
    WeakKeyDictionary()
)


def _get_embeddings_for_running_loop() -> Any:
    """Return an Ollama embeddings client scoped to the active event loop."""
    loop = asyncio.get_running_loop()
    embeddings = _embeddings_cache.get(loop)
    if embeddings is None:
        embeddings = get_embeddings()
        _embeddings_cache[loop] = embeddings
    return embeddings


def _rows_to_documents(rows: Iterable[Any], min_score: float) -> list[Document]:
    """Convert DB rows into cited documents and drop weak matches."""
    documents: list[Document] = []
    for chunk, dist in rows:
        score = 1.0 - float(dist)
        if score < min_score:
            continue
        documents.append(
            Document(
                page_content=chunk.content,
                metadata={
                    # Similarity, not distance — what the UI shows.
                    "score": score,
                    "file_path": chunk.file_path,
                    "chunk_index": chunk.chunk_index,
                    "page_number": chunk.page_number,
                    "source_type": chunk.source_type,
                    "namespace": getattr(chunk, "namespace", "raw"),
                },
            )
        )
    return documents


class RetrievalService:
    """Top-k cosine retrieval over the ``chunks`` table."""

    async def retrieve(
        self,
        question: str,
        top_k: int = 10,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        """Embed ``question`` and return the ``top_k`` most-similar chunks.

        Args:
            question: Natural-language query string.
            top_k: Number of chunks to return. Bounded 1..50 at the API
                layer (:class:`~app.models.schemas.QueryRequest`) and clamped
                to at least 1 here for direct service callers.
            namespace: Optional row namespace, such as ``"wiki"`` or ``"raw"``.
            file_paths: Optional exact source paths to restrict retrieval to.
                Used for current-chat artifact lookup without polluting the
                embedded query text with filenames.

        Returns:
            Up to ``top_k`` LangChain ``Document``s, ordered by
            descending similarity. Each carries ``score``, ``file_path``,
            ``chunk_index``, ``page_number``, and ``source_type`` in
            ``metadata``.
        """
        top_k = max(1, top_k)

        # One round-trip to Ollama for the query vector. Cache the client
        # per loop because httpx/anyio async transports are loop-bound.
        query_vec = await _get_embeddings_for_running_loop().aembed_query(question)

        # ``cosine_distance`` is provided by ``pgvector.sqlalchemy``;
        # it compiles down to the ``<=>`` operator at SQL time. We label
        # it so we can both order by it AND pull it back in the result
        # set without re-computing.
        distance = ChunkRecord.embedding.cosine_distance(query_vec)
        max_distance = 1.0 - settings.retrieval_min_score

        filters = [distance <= max_distance]
        if namespace is not None:
            filters.append(ChunkRecord.namespace == namespace)
        if file_paths:
            filters.append(ChunkRecord.file_path.in_(file_paths))

        stmt = (
            select(ChunkRecord, distance.label("distance"))
            .where(*filters)
            .order_by(distance)
            .limit(top_k)
        )

        async with AsyncSessionLocal() as session:
            result = await session.execute(stmt)
            # ``.all()`` materialises the rows so the session can close
            # cleanly before we walk them — important because NullPool
            # would otherwise hold the connection open past return.
            rows = result.all()

        # Keep the Python filter as a defense-in-depth mirror of the SQL
        # threshold, so mocked rows and future query changes still obey
        # the no-weak-context contract.
        return _rows_to_documents(rows, min_score=settings.retrieval_min_score)
