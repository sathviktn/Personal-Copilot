"""Retrieval over the ``ChunkRecord`` table: pgvector + full-text hybrid.

Given a natural-language question, this service:

1. Embeds the question with the same Ollama model used at ingest time
   (via the shared :func:`get_embeddings` factory — see ADR-004 on why
   query and document embeddings MUST come from the same model).
2. Runs a cosine-distance ``ORDER BY embedding <=> :q LIMIT k`` against
   the ``chunks`` table — and, when ``HYBRID_SEARCH_ENABLED`` (default),
   a Postgres full-text ranking beside it, merging the two with
   Reciprocal Rank Fusion (Cormack et al., SIGIR 2009; k=60).
3. Returns the top-k rows as LangChain ``Document`` objects with
   citation metadata attached.

Why hybrid: personal corpora are full of exact identifiers (project
names, acronyms, filenames) that dense embeddings under-rank. A keyword
hit is admitted even when its cosine similarity sits below
``RETRIEVAL_MIN_SCORE`` — the exact-term match is itself the relevance
evidence, and the grounding prompt still refuses if the chunk doesn't
actually answer the question.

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
import logging
import re
from collections.abc import Hashable, Iterable, Sequence
from typing import Any, TypeVar
from weakref import WeakKeyDictionary

from langchain_core.documents import Document
from sqlalchemy import func, literal_column, select
from sqlalchemy.sql.elements import ColumnElement

from app.core import health_state
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.chunk import SEARCH_TSVECTOR_SQL, ChunkRecord
from app.services.answer_trace import trace_stage
from app.services.ingestion import get_embeddings

logger = logging.getLogger(__name__)

# The full-text GIN index's own expression, so the planner can use it: a
# chunk's situating line (#169) is searched with its text; NULL adds nothing.
_SEARCH_VECTOR: ColumnElement[Any] = literal_column(SEARCH_TSVECTOR_SQL)

K = TypeVar("K", bound=Hashable)


def _or_tsquery_text(question: str) -> str:
    """Turn a question into an OR-of-terms tsquery input string.

    ``plainto_tsquery`` ANDs every term, which is far too strict for
    question-style input ("what is the budget status of ZEPHYR9?" would
    require a chunk to contain *status* too). ORing the terms lets any
    overlap match while ``ts_rank`` still rewards chunks matching more
    of them. Tokens are stripped to alphanumerics so user text can never
    inject tsquery syntax; Postgres drops stop words on its side.
    """
    tokens = [t for t in re.findall(r"[A-Za-z0-9]+", question) if len(t) > 1]
    return " | ".join(tokens)


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[K]], k: int = 60
) -> list[tuple[K, float]]:
    """Merge ranked lists with RRF: score(d) = Σ 1 / (k + rank(d)).

    Ranks are 1-based within each list; items missing from a list simply
    contribute nothing for it. Returns (item, fused_score) pairs sorted
    by descending score. ~5 lines of math is the whole reason RRF beats
    fancier fusion at this scale — no score calibration, no tuning
    (Cormack, Clarke & Buettcher, SIGIR 2009).
    """
    scores: dict[K, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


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


async def _embed_query(question: str) -> list[float]:
    """One round-trip to Ollama for the query vector.

    The client is cached per loop because httpx/anyio async transports are
    loop-bound. Timed as the ``embed`` stage when an answer trace is active
    (#184).
    """
    with trace_stage("embed"):
        return await _get_embeddings_for_running_loop().aembed_query(question)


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


def _scope_filters(
    namespace: str | None, file_paths: list[str] | None
) -> list[ColumnElement[bool]]:
    """Shared namespace/file-path filters for both retrieval legs."""
    filters: list[ColumnElement[bool]] = []
    if namespace is not None:
        filters.append(ChunkRecord.namespace == namespace)
    if file_paths:
        filters.append(ChunkRecord.file_path.in_(file_paths))
    return filters


def _row_key(chunk: Any) -> tuple[str, str, int, int]:
    """Stable identity for RRF fusion across the two rankings.

    ``getattr`` default mirrors `_rows_to_documents` so pre-namespace
    test fakes and rows keep working.
    """
    return (
        getattr(chunk, "namespace", "raw"),
        chunk.file_path,
        chunk.page_number,
        chunk.chunk_index,
    )


class RetrievalService:
    """Top-k retrieval over the ``chunks`` table (cosine + optional hybrid)."""

    async def retrieve(
        self,
        question: str,
        top_k: int = 10,
        namespace: str | None = None,
        file_paths: list[str] | None = None,
    ) -> list[Document]:
        """Return the ``top_k`` most-relevant chunks for ``question``.

        With ``HYBRID_SEARCH_ENABLED`` (default) this fuses the pgvector
        cosine ranking with a Postgres full-text ranking via RRF; with it
        disabled, behavior is the original pure-cosine retrieval.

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
            Up to ``top_k`` LangChain ``Document``s, best-first. Each
            carries ``score`` (cosine similarity — shown by the UI even
            for keyword-ranked hits), ``file_path``, ``chunk_index``,
            ``page_number``, ``source_type``, and ``namespace`` in
            ``metadata``.
        """
        top_k = max(1, top_k)

        query_vec = await _embed_query(question)

        vector_rows = await self._vector_rows(
            query_vec, question, top_k, namespace, file_paths
        )
        if not settings.hybrid_search_enabled:
            # Keep the Python filter as a defense-in-depth mirror of the
            # SQL threshold, so mocked rows and future query changes still
            # obey the no-weak-context contract.
            return _rows_to_documents(
                vector_rows, min_score=settings.retrieval_min_score
            )

        keyword_rows = await self._keyword_rows(
            query_vec, question, top_k, namespace, file_paths
        )
        return self._fuse(vector_rows, keyword_rows, top_k)

    async def _vector_rows(
        self,
        query_vec: list[float],
        question: str,
        top_k: int,
        namespace: str | None,
        file_paths: list[str] | None,
    ) -> list[Any]:
        """The dense leg: cosine ranking with the min-similarity floor."""
        del question  # embedded upstream; kept for signature symmetry
        # ``cosine_distance`` is provided by ``pgvector.sqlalchemy``;
        # it compiles down to the ``<=>`` operator at SQL time. We label
        # it so we can both order by it AND pull it back in the result
        # set without re-computing.
        distance = ChunkRecord.embedding.cosine_distance(query_vec)
        max_distance = 1.0 - settings.retrieval_min_score

        stmt = (
            select(ChunkRecord, distance.label("distance"))
            .where(distance <= max_distance, *_scope_filters(namespace, file_paths))
            .order_by(distance)
            .limit(top_k)
        )
        async with AsyncSessionLocal() as session:
            result = await session.execute(stmt)
            # ``.all()`` materialises the rows so the session can close
            # cleanly before we walk them — important because NullPool
            # would otherwise hold the connection open past return.
            return list(result.all())

    async def _keyword_rows(
        self,
        query_vec: list[float],
        question: str,
        top_k: int,
        namespace: str | None,
        file_paths: list[str] | None,
    ) -> list[Any]:
        """The sparse leg: Postgres full-text match ranked by ``ts_rank``.

        Terms are OR-ed (see :func:`_or_tsquery_text`) so any real overlap
        matches, while ``ts_rank`` rewards chunks matching more of them.
        The cosine distance is selected alongside purely so keyword-only
        hits still carry a similarity ``score`` for the UI — there is
        deliberately NO min-score floor here (the exact-term match is the
        relevance evidence; see module docstring).
        """
        tsquery_text = _or_tsquery_text(question)
        if not tsquery_text:
            return []
        document_vector = _SEARCH_VECTOR
        query_terms = func.to_tsquery("english", tsquery_text)
        distance = ChunkRecord.embedding.cosine_distance(query_vec)

        stmt = (
            select(ChunkRecord, distance.label("distance"))
            .where(
                document_vector.op("@@")(query_terms),
                *_scope_filters(namespace, file_paths),
            )
            .order_by(func.ts_rank(document_vector, query_terms).desc())
            .limit(top_k)
        )
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(stmt)
                rows = list(result.all())
        except Exception as exc:
            # An all-stop-word question can yield an empty tsquery, which
            # some Postgres versions reject. The keyword leg is an
            # enhancement — degrade to vector-only rather than failing
            # the whole query, but surface it in /health (#32).
            logger.exception("full-text retrieval leg failed; using vector only")
            health_state.record_hybrid_search(health_state.describe_exception(exc))
            return []
        health_state.record_hybrid_search(None)
        return rows

    def _fuse(
        self,
        vector_rows: list[Any],
        keyword_rows: list[Any],
        top_k: int,
    ) -> list[Document]:
        """RRF-merge the two rankings and return the top-k as documents."""
        rows_by_key = {
            _row_key(chunk): (chunk, dist)
            for chunk, dist in [*vector_rows, *keyword_rows]
        }
        fused = reciprocal_rank_fusion(
            [
                [_row_key(chunk) for chunk, _ in vector_rows],
                [_row_key(chunk) for chunk, _ in keyword_rows],
            ],
            k=settings.rrf_k,
        )
        merged_rows = [rows_by_key[key] for key, _ in fused[:top_k]]
        # min_score=-1.0: the vector leg already applied the floor in SQL,
        # and keyword hits are admitted below it by design.
        return _rows_to_documents(merged_rows, min_score=-1.0)
