"""Forget documents that are no longer in their folder (#175).

Ingestion only ever *adds or replaces* a file's chunks, so without this
module a file deleted from a source folder stayed in the index (and in
the compiled wiki) and stayed answerable. Reconciliation is the missing
half, done in exactly one place:

* :func:`reconcile_source` takes the set of source-relative paths that are
  ingestible on disk right now and deletes every raw chunk of that source
  whose path is not in it. It is scoped by ``source_id``, so another
  source holding the same relative path, a chat upload, or a one-off
  ``/ingest`` folder (``source_id`` NULL) is never touched.
* :func:`forget_orphan_wiki_pages` deletes wiki pages whose original file
  has no raw chunk left anywhere, plus the corpus index that still lists
  them. ``/wiki/status`` then reports the wiki stale until it is recompiled
  (``app/api/wiki.py``), which rebuilds the index from what remains.
* :func:`present_relative_paths` builds the on-disk set with a *strict*
  walk: an unmounted, renamed or unreadable folder raises instead of
  looking empty, so a sync can never mass-delete on a missing drive.

Callers pass their own ``AsyncSession`` so the deletes land in the same
transaction as the source row's new counts (``app/api/sources.py``,
``app/api/watcher.py``).
"""

from collections.abc import Iterable
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, distinct, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.connectors.local_folder import LocalFolderConnector
from app.models.chunk import ChunkRecord
from app.models.source import SourceRecord
from app.services.wiki_paths import WIKI_INDEX_PATH, WIKI_PATH_PREFIX


def present_relative_paths(folder_path: Path | str) -> set[str]:
    """Return the ingestible files under ``folder_path``, source-relative.

    Uses the connector's own rules (``SUPPORTED_SUFFIXES``, hidden files and
    folders skipped), so "not in this set" means "not ingestible any more":
    deleted, renamed, moved into a hidden folder, or renamed to an
    unsupported type.

    Raises:
        OSError: The folder is missing, not a directory, or any folder in
            the tree cannot be listed. Callers must then delete nothing.
    """
    connector = LocalFolderConnector(root_path=Path(folder_path))
    # A link that points outside the folder is not "present" (#259): it is
    # never ingested, so any chunk still filed under its name is forgotten.
    relative = map(
        connector.relative_inside, connector.iter_supported_files(strict=True)
    )
    return {path for path in relative if path is not None}


def _owned_raw(source_id: UUID) -> tuple:
    """WHERE clauses selecting one source's raw chunks."""
    return (ChunkRecord.namespace == "raw", ChunkRecord.source_id == source_id)


async def reconcile_source(
    session: AsyncSession, source_id: UUID, present: Iterable[str]
) -> list[str]:
    """Delete one source's raw chunks for files no longer on disk.

    Args:
        session: Open session; the caller owns the transaction.
        source_id: The source whose chunks are reconciled. Nothing else is
            touched.
        present: Source-relative paths ingestible on disk right now. An
            empty iterable is a legitimate "every file was deleted".

    Returns:
        The removed paths, sorted (empty when nothing changed).
    """
    indexed = set(
        (
            await session.execute(
                select(ChunkRecord.file_path).where(*_owned_raw(source_id)).distinct()
            )
        ).scalars()
    )
    removed = sorted(indexed - set(present))
    if removed:
        await session.execute(
            delete(ChunkRecord).where(
                *_owned_raw(source_id), ChunkRecord.file_path.in_(removed)
            )
        )
        await forget_orphan_wiki_pages(session)
    return removed


async def forget_orphan_wiki_pages(
    session: AsyncSession, drop_index: bool = True
) -> int:
    """Delete wiki pages whose original file has no raw chunk left.

    The wiki merges same-path files from every source into one page, so a
    page stays while *any* raw chunk with its original path remains.

    Args:
        session: Open session; the caller owns the transaction.
        drop_index: Also delete the corpus index when a page went, because
            it still lists that page. The compiler passes ``False``: it has
            just written a fresh index.

    Returns:
        How many wiki chunk rows were deleted.
    """
    raw = aliased(ChunkRecord)
    # substr is 1-based: strip the "wiki/" prefix to get the original path,
    # comparing against raw.file_path directly so its index can be used.
    origin = func.substr(ChunkRecord.file_path, len(WIKI_PATH_PREFIX) + 1)
    result = await session.execute(
        delete(ChunkRecord).where(
            ChunkRecord.namespace == "wiki",
            ChunkRecord.file_path != WIKI_INDEX_PATH,
            ~exists().where(raw.namespace == "raw", raw.file_path == origin),
        )
    )
    deleted = int(getattr(result, "rowcount", 0) or 0)
    if deleted and drop_index:
        await session.execute(
            delete(ChunkRecord).where(
                ChunkRecord.namespace == "wiki",
                ChunkRecord.file_path == WIKI_INDEX_PATH,
            )
        )
    return deleted


async def source_counts(session: AsyncSession, source_id: UUID) -> tuple[int, int]:
    """Return ``(documents, chunks)`` the index holds for one source."""
    row = (
        await session.execute(
            select(func.count(distinct(ChunkRecord.file_path)), func.count()).where(
                *_owned_raw(source_id)
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def reconcile_source_row(
    session: AsyncSession, row: SourceRecord, present: Iterable[str] | None
) -> list[str]:
    """Reconcile one source and set its counts to what the index now holds.

    Args:
        session: Open session; the caller owns the transaction.
        row: The source row to update.
        present: The folder listing, or ``None`` when no trustworthy
            listing exists (Google Drive skips folders it fails to list):
            then nothing is deleted and only the counts are refreshed.

    Returns:
        The removed paths, sorted.
    """
    removed = (
        [] if present is None else await reconcile_source(session, row.id, present)
    )
    row.documents, row.chunks = await source_counts(session, row.id)
    return removed
