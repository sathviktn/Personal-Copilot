"""Read-only queries over what the knowledge base holds (#183).

Backs the user-facing "Indexed files" view (``app.api.knowledge``) and
shares its namespace counting with the admin API (``app.services.admin_data``),
so a user route never imports "admin" code and the two never disagree on
what a count means.

Load-bearing decisions:

* **Documents, not storage.** Everything a user sees is keyed by their own
  document path (the ``raw`` namespace), the same path a citation names.
  Compiled wiki pages (``wiki/<path>``) show up only as a ``has_wiki_page``
  flag on the document they came from (:mod:`app.services.wiki_paths`);
  their internal paths are never listed or addressable.
* **Named columns only.** Every ``select`` names its columns, so ids,
  ``source_id`` and the 768-float embedding are never loaded, let alone
  returned.
* **Wiki state mirrors ``/wiki/status``.** "Stale" uses the #52/#175 rule
  (documents changed after the last compile, or the corpus index is gone),
  with one more distinction for display: a wiki that was never compiled is
  ``not_compiled`` rather than ``stale``.
* **Stable paging.** Passages are ordered by page, chunk, then time and row
  id, so ``offset``/``limit`` pages never repeat or skip a passage even when
  two sources indexed a file under the same relative path.
* **A mixed index is visible.** Contextual retrieval (#169) applies at
  ingest, so flipping the flag leaves files indexed the old way until their
  source is synced; the summary reports the flag and how many documents have
  situating lines, so "on, but 3 of 24 files" shows.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.chunk import ChunkRecord
from app.services.wiki_paths import WIKI_INDEX_PATH, wiki_page_path

#: The chunk namespaces the app writes; always reported, even when empty.
NAMESPACES: tuple[str, ...] = ("raw", "wiki")
#: The namespace holding the user's own documents.
RAW = "raw"
#: The namespace holding compiled wiki pages.
WIKI = "wiki"

SessionFactory = async_sessionmaker[AsyncSession]


async def count_per_namespace(session: AsyncSession, column: Any) -> dict[str, int]:
    """``count(column)`` grouped by chunk namespace, zero-filled.

    Args:
        session: An open session.
        column: What to count, e.g. ``ChunkRecord.id`` (chunks) or
            ``ChunkRecord.file_path.distinct()`` (files).

    Returns:
        ``{"raw": n, "wiki": m}``, plus any other namespace found.
    """
    rows = await session.execute(
        select(ChunkRecord.namespace, func.count(column)).group_by(
            ChunkRecord.namespace
        )
    )
    counts = {namespace: 0 for namespace in NAMESPACES}
    counts.update({namespace: int(total) for namespace, total in rows.all()})
    return counts


@dataclass(frozen=True)
class WikiFreshness:
    """When documents and the wiki last changed, and whether the index exists.

    The one staleness rule (#52, #175), shared by ``/wiki/status`` and the
    Indexed files summary (#255) so the two can never disagree.

    Attributes:
        raw_at: Newest ``indexed_at`` of a document chunk, ``None`` if none.
        wiki_at: Newest ``indexed_at`` of a wiki chunk: every successful
            compile rewrites the wiki rows, so this is the last compile.
        has_index: Whether the compiled corpus index page exists. Removing a
            document deletes its wiki page *and* the index that lists it
            (``app.services.reconcile``), and a deletion does not bump
            ``raw_at``, so a missing index is how a removal shows.
    """

    raw_at: datetime | None
    wiki_at: datetime | None
    has_index: bool

    @property
    def stale(self) -> bool:
        """Documents exist and changed after the last compile (or never had one)."""
        if self.raw_at is None:
            return False
        if self.wiki_at is None:
            return True
        return self.raw_at > self.wiki_at or not self.has_index


async def read_wiki_freshness(session: AsyncSession) -> WikiFreshness:
    """Read :class:`WikiFreshness` from the chunks table (survives restarts)."""
    newest = dict(
        (
            await session.execute(
                select(ChunkRecord.namespace, func.max(ChunkRecord.indexed_at))
                .where(ChunkRecord.namespace.in_(NAMESPACES))
                .group_by(ChunkRecord.namespace)
            )
        ).all()
    )
    index_row = await session.execute(
        select(ChunkRecord.id)
        .where(ChunkRecord.namespace == WIKI, ChunkRecord.file_path == WIKI_INDEX_PATH)
        .limit(1)
    )
    return WikiFreshness(
        raw_at=newest.get(RAW),
        wiki_at=newest.get(WIKI),
        has_index=index_row.first() is not None,
    )


async def _wiki_summary(session: AsyncSession) -> dict[str, Any]:
    """Wiki state, page count (index excluded) and last compile time.

    ``state`` refines :attr:`WikiFreshness.stale` for display: a wiki that
    was never compiled is ``not_compiled`` rather than ``stale``.
    """
    freshness = await read_wiki_freshness(session)
    pages = await session.scalar(
        select(func.count(ChunkRecord.file_path.distinct())).where(
            ChunkRecord.namespace == WIKI, ChunkRecord.file_path != WIKI_INDEX_PATH
        )
    )
    if freshness.wiki_at is None:
        state = "not_compiled"
    elif freshness.stale:
        state = "stale"
    else:
        state = "up_to_date"
    return {"state": state, "pages": int(pages or 0), "compiled_at": freshness.wiki_at}


async def _contextual_summary(session: AsyncSession) -> dict[str, Any]:
    """The flag, and how many documents have at least one situating line."""
    stmt = select(func.count(ChunkRecord.file_path.distinct())).where(
        ChunkRecord.namespace == RAW, ChunkRecord.context.is_not(None)
    )
    return {
        "enabled": settings.contextual_retrieval_enabled,
        "files_with_context": int(await session.scalar(stmt) or 0),
    }


async def summarize(
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, Any]:
    """Document and passage counts plus the wiki's state.

    Returns:
        ``{"files", "passages", "wiki": {"state", "pages", "compiled_at"},
        "contextual_retrieval": {"enabled", "files_with_context"}}``.
    """
    async with session_factory() as session:
        files = await count_per_namespace(session, ChunkRecord.file_path.distinct())
        passages = await count_per_namespace(session, ChunkRecord.id)
        wiki = await _wiki_summary(session)
        contextual = await _contextual_summary(session)
    return {
        "files": files[RAW],
        "passages": passages[RAW],
        "wiki": wiki,
        "contextual_retrieval": contextual,
    }


async def list_documents(
    session_factory: SessionFactory = AsyncSessionLocal,
) -> list[dict[str, Any]]:
    """Every indexed document, by path, with its passages and wiki flag.

    ``indexed_at`` is the newest passage's time: when the file was last
    (re-)indexed. A path indexed by two sources is listed once.
    """
    stmt = (
        select(
            ChunkRecord.file_path,
            func.count(),
            func.max(ChunkRecord.indexed_at),
        )
        .where(ChunkRecord.namespace == RAW)
        .group_by(ChunkRecord.file_path)
        .order_by(ChunkRecord.file_path)
    )
    pages = select(ChunkRecord.file_path).where(ChunkRecord.namespace == WIKI)
    async with session_factory() as session:
        rows = (await session.execute(stmt)).all()
        page_paths = set((await session.execute(pages.distinct())).scalars())
    return [
        {
            "file_path": path,
            "passages": int(total),
            "indexed_at": newest,
            "has_wiki_page": wiki_page_path(path) in page_paths,
        }
        for path, total, newest in rows
    ]


def _document_filter(file_path: str) -> tuple[Any, Any]:
    """WHERE clauses selecting one document's ``raw`` chunks."""
    return (ChunkRecord.namespace == RAW, ChunkRecord.file_path == file_path)


def _passages_page(file_path: str, offset: int, limit: int) -> Select[int, int, str]:
    """Statement for one page of a document's passages, in reading order."""
    return (
        select(
            ChunkRecord.page_number,
            ChunkRecord.chunk_index,
            ChunkRecord.content.label("text"),
        )
        .where(*_document_filter(file_path))
        # Row id last: a deterministic tiebreak, never returned.
        .order_by(
            ChunkRecord.page_number,
            ChunkRecord.chunk_index,
            ChunkRecord.indexed_at,
            ChunkRecord.id,
        )
        .offset(offset)
        .limit(limit)
    )


async def read_passages(
    file_path: str,
    offset: int,
    limit: int,
    session_factory: SessionFactory = AsyncSessionLocal,
) -> dict[str, Any] | None:
    """One page of a document's passages, in reading order.

    Args:
        file_path: The document's path, exactly as :func:`list_documents`
            reports it. Wiki page paths are not documents and match nothing.
        offset: Passages to skip (0-based).
        limit: Most passages to return.

    Returns:
        ``{"file_path", "total", "offset", "limit", "passages"}``, or
        ``None`` when ``file_path`` is not an indexed document.
    """
    count = (
        select(func.count())
        .select_from(ChunkRecord)
        .where(*_document_filter(file_path))
    )
    async with session_factory() as session:
        total = (await session.execute(count)).scalar_one()
        if not total:
            return None
        page = _passages_page(file_path, offset, limit)
        rows = (await session.execute(page)).mappings().all()
    return {
        "file_path": file_path,
        "total": int(total),
        "offset": offset,
        "limit": limit,
        "passages": [dict(row) for row in rows],
    }
