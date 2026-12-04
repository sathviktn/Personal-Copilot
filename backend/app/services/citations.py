"""Turn the chunks an answer was built from into the citations the UI shows.

Retrieval returns chunks; people trust or distrust an answer by *file*.
Before #157 every retrieved chunk became a source card, so one answer
listed the same file three times, cited unrelated files that only rode in
on the keyword leg, and named generated ``wiki/...`` pages the user never
wrote. This module is display policy only: the model still receives every
retrieved chunk (``RagService`` passes the untouched list to the answerer).

The rule, in order:

1. **Map to the user's document.** A raw chunk cites its ``file_path``. A
   wiki chunk cites the raw file its page was compiled from
   (:func:`~app.services.wiki_compiler.origin_of_wiki_path`); the corpus
   index has no single origin and is cited as itself.
2. **One source per file.** Passages are grouped by that path; the source
   keeps the best passage's score and location plus a ``passages`` count.
3. **Retriever order.** Files keep the order of their first passage in
   the retrieved list. That order is the relevance judgement (hybrid RRF
   can rank an exact keyword match above a higher cosine score, and
   current-chat uploads are prioritised), so it is not re-sorted by score.
4. **Origin over generated.** Pages with no origin are dropped whenever at
   least one original document is cited.
5. **Drop weak files.** The first file is always kept, so an answer always
   has a citation (a keyword-only hit can legitimately carry a low cosine
   score). Every other file is dropped when its best score is below
   ``RETRIEVAL_MIN_SCORE`` *or* more than ``CITATION_SCORE_MARGIN`` under
   the best score among the cited files. Unscored files are kept: there is
   no evidence to drop them on.
"""

from dataclasses import dataclass

from langchain_core.documents import Document

from app.core.config import settings
from app.models.schemas import QuerySource
from app.services.wiki_compiler import origin_of_wiki_path


@dataclass
class _FileCitation:
    """A file being assembled from its passages, in first-seen order."""

    source: QuerySource
    has_origin: bool


def _passage_source(doc: Document) -> tuple[QuerySource, bool]:
    """Describe one chunk as a citation of the user's document.

    Returns:
        The single-passage source and whether it names an original document
        (``False`` only for wiki pages without one, such as the index).
    """
    metadata = doc.metadata
    file_path = str(metadata.get("file_path", "unknown"))
    namespace = str(metadata.get("namespace", "raw"))
    score = metadata.get("score")
    if namespace != "wiki":
        return (
            QuerySource(
                file_path=file_path,
                namespace=namespace,
                page_number=metadata.get("page_number"),
                chunk_index=metadata.get("chunk_index"),
                score=score,
            ),
            True,
        )
    origin = origin_of_wiki_path(file_path)
    # Wiki page/chunk numbers index the generated page, not the user's
    # file, so they are left out rather than shown as a false location.
    source = QuerySource(file_path=origin or file_path, namespace="wiki", score=score)
    return source, origin is not None


def citation_path(doc: Document) -> str:
    """The file path a citation of ``doc`` would carry (rule step 1).

    Answer traces (#184) use it to mark which retrieved passages were cited.
    """
    return _passage_source(doc)[0].file_path


def _is_better(candidate: QuerySource, current: QuerySource) -> bool:
    """True when ``candidate`` should replace ``current`` as the best passage."""
    if candidate.score is None:
        return False
    return current.score is None or candidate.score > current.score


def _group_by_file(docs: list[Document]) -> list[_FileCitation]:
    """Collapse passages into one citation per file (rule steps 1–2)."""
    by_path: dict[str, _FileCitation] = {}
    for doc in docs:
        source, has_origin = _passage_source(doc)
        existing = by_path.get(source.file_path)
        if existing is None:
            by_path[source.file_path] = _FileCitation(source, has_origin)
            continue
        passages = existing.source.passages + 1
        if _is_better(source, existing.source):
            existing.source = source
        existing.source.passages = passages
    return list(by_path.values())


def _is_strong_enough(score: float | None, best_score: float | None) -> bool:
    """Rule step 5 for every file after the first one."""
    if score is None or best_score is None:
        return True
    floor = max(
        settings.retrieval_min_score, best_score - settings.citation_score_margin
    )
    return score >= floor


def citations_from_documents(docs: list[Document]) -> list[QuerySource]:
    """Build the deduplicated, filtered citation list for an answer.

    Args:
        docs: The chunks the answer was generated from, in retrieval order,
            each carrying ``file_path``, ``namespace`` and usually ``score``,
            ``page_number`` and ``chunk_index`` metadata.

    Returns:
        One :class:`QuerySource` per cited file, in retrieval order, following the
        rule in this module's docstring. Empty only when ``docs`` is empty.
    """
    citations = _group_by_file(docs)
    if any(c.has_origin for c in citations):
        citations = [c for c in citations if c.has_origin]
    if not citations:
        return []
    scores = [c.source.score for c in citations if c.source.score is not None]
    best_score = max(scores, default=None)
    first, *rest = citations
    kept = [c for c in rest if _is_strong_enough(c.source.score, best_score)]
    return [first.source, *(c.source for c in kept)]
