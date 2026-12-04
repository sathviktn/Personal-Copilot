"""Where compiled wiki pages live in the ``chunks`` table.

Every wiki page is stored under ``wiki/<raw source path>``; the corpus
index is ``wiki/index.md``. The ``chunks`` table keeps typed columns only
(no metadata blob, ADR-003), so this prefix is the durable record of which
user document a page was compiled from. Citations map a page back to its
original (#157) and reconciliation deletes a page once its original is
gone (#175).

Kept in its own dependency-free module so both the compiler and
``app.services.reconcile`` (imported by ingestion, which the compiler
imports) can use it without an import cycle.
"""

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
