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
   (:func:`~app.services.wiki_paths.origin_of_wiki_path`); the corpus
   index has no single origin and is cited as itself.
2. **One source per file.** Passages are grouped by that path; the source
   keeps the best passage's score and location plus a ``passages`` count.
3. **Retriever order.** Files keep the order of their first passage in
   the retrieved list. That order is the relevance judgement (hybrid RRF
   can rank an exact keyword match above a higher cosine score, and
   current-chat uploads are prioritised), so it is not re-sorted by score.
4. **Origin over generated.** Pages with no origin are dropped whenever at
   least one original document is cited.
5. **Keep only files the answer used.** The first file is always kept, so
   an answer always has a citation (a keyword-only hit can legitimately
   carry a low cosine score). When the answer has *anchors* (below), every
   other file is cited exactly when one of its passages contains one,
   whatever its score: the answer demonstrably used it (#234: a
   multi-document answer's second file routinely scores well under the
   first), and a near neighbour that holds none of the answer's facts was
   not used, however close its score (#284: a packing list at 0.60 beside
   the trip plan at 0.67 for "where am I staying in Kyoto?"). When there is
   no answer or it has no anchors, the score rule decides: a file is
   dropped when its best score is below ``RETRIEVAL_MIN_SCORE`` *or* more
   than ``CITATION_SCORE_MARGIN`` under the best score among the cited
   files, and unscored files are kept, as there is no evidence to drop
   them on.

An anchor is a specific token of the answer that the question did not
already contain: a number of two or more characters (``400``, ``15.1``,
``N4``) other than a bare year (``2027`` alone heads too many notes;
#284), a joined identifier (``restart-worker``, ``api_v2``), or a
capitalised word of three or more letters that does not start a sentence
(``Narita``). A month or weekday counts only together with its number
(``3 April``, ``May 2027``): alone it heads too many notes, and so does a
year. Filler words
are never anchors, so a bystander that merely shares vocabulary with the
answer is still held to the score rule, and nothing here calls the model
or lets it name a source.
"""

import re
from dataclasses import dataclass, field

from langchain_core.documents import Document

from app.core.config import settings
from app.models.schemas import QuerySource
from app.services.wiki_paths import origin_of_wiki_path


@dataclass
class _FileCitation:
    """A file being assembled from its passages, in first-seen order."""

    source: QuerySource
    has_origin: bool
    texts: list[str] = field(default_factory=list)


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
            by_path[source.file_path] = _FileCitation(
                source, has_origin, [doc.page_content]
            )
            continue
        existing.texts.append(doc.page_content)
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


# A word-ish token: letters/digits, with inner joiners (15.1, 1,200,
# restart-worker, 3/4, api_v2) but never a leading or trailing one.
_TOKEN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._,:/'-]*[A-Za-z0-9])?")
# Characters that may sit between a sentence break and its first word.
_OPENERS = " \t\"'([*`#>_"
_SENTENCE_BREAKS = ".!?:;|\n"
# Months and weekdays (and their short forms) anchor only beside a number.
_CALENDAR_WORDS = frozenset(
    "january february march april may june july august september october "
    "november december jan feb mar apr jun jul aug sep sept oct nov dec "
    "monday tuesday wednesday thursday friday saturday sunday "
    "mon tue tues wed thu thur thurs fri sat sun".split()
)
# A bare year: "2027" heads trip notes, goals and logs alike, so on its own
# it does not show that the answer used a file (#284). "May 2027" still does.
_YEAR = re.compile(r"(?:19|20)\d\d")
_BULLET = re.compile(r"(?:^|\n)\s*(?:[-+]|\d+[.)])$")


@dataclass(frozen=True)
class _Anchor:
    """A specific answer token and whether its case must match."""

    text: str
    case_sensitive: bool


def _starts_sentence(answer: str, start: int) -> bool:
    """True when the token at ``start`` opens a sentence, line or bullet."""
    prefix = answer[:start].rstrip(_OPENERS)
    return not prefix or prefix[-1] in _SENTENCE_BREAKS or bool(_BULLET.search(prefix))


def _anchor_for(token: str, answer: str, start: int) -> _Anchor | None:
    """Classify one answer token (module docstring); ``None`` if not specific."""
    if _YEAR.fullmatch(token):
        return None  # only inside a date; see _date_anchor (#284)
    if any(ch.isdigit() for ch in token):
        return _Anchor(token, False) if len(token) >= 2 else None
    if any(ch in "-_/" for ch in token):
        return _Anchor(token, False)
    if token.lower() in _CALENDAR_WORDS:
        return None  # only with its number; see _date_anchor
    if len(token) >= 3 and token[0].isupper() and token.isalpha():
        return None if _starts_sentence(answer, start) else _Anchor(token, True)
    return None


def _date_anchor(
    matches: list[re.Match[str]], index: int, answer: str
) -> _Anchor | None:
    """``3 April``, ``April 3`` or ``May 2027``: a calendar word with its number.

    A month or weekday on its own is in too many notes ("August 2026" heads
    meeting notes) to show that the answer used a file.
    """
    word = matches[index]
    if word.group().lower() not in _CALENDAR_WORDS:
        return None
    for other in (index - 1, index + 1):
        if 0 <= other < len(matches) and matches[other].group().isdigit():
            near = matches[other]
            first, last = sorted((word, near), key=lambda m: m.start())
            if answer[first.end() : last.start()] == " ":
                return _Anchor(answer[first.start() : last.end()], False)
    return None


def _occurs(anchor: str, text: str, case_sensitive: bool = False) -> bool:
    """Whole-token match: ``400`` is in ``$400/month``, not in ``1.400.2``.

    Zero cents are the same amount (``912`` matches ``912.00``); any other
    decimal is a different number (``400`` does not match ``400.5``).
    """
    # Not glued to a letter/digit, nor part of a longer number on either side.
    before, after = r"(?<![A-Za-z0-9])(?<!\d[.,:])", r"(?:\.0+)?(?![A-Za-z0-9]|[.,:]\d)"
    pattern = before + re.escape(anchor) + after
    return re.search(pattern, text, 0 if case_sensitive else re.IGNORECASE) is not None


def answer_anchors(answer: str, question: str = "") -> list[_Anchor]:
    """The answer's specific tokens that the question did not already contain."""
    clean = answer.replace("**", "").replace("`", "")
    matches = list(_TOKEN.finditer(clean))
    anchors: dict[str, _Anchor] = {}
    for index, match in enumerate(matches):
        anchor = _anchor_for(match.group(), clean, match.start()) or _date_anchor(
            matches, index, clean
        )
        if anchor and anchor.text not in anchors and not _occurs(anchor.text, question):
            anchors[anchor.text] = anchor
    return list(anchors.values())


def _bears_answer(citation: _FileCitation, anchors: list[_Anchor]) -> bool:
    """True when one of the file's passages contains an answer anchor."""
    return any(
        _occurs(a.text, text, a.case_sensitive)
        for a in anchors
        for text in citation.texts
    )


def citations_from_documents(
    docs: list[Document], answer: str | None = None, question: str = ""
) -> list[QuerySource]:
    """Build the deduplicated, filtered citation list for an answer.

    Args:
        docs: The chunks the answer was generated from, in retrieval order,
            each carrying ``file_path``, ``namespace`` and usually ``score``,
            ``page_number`` and ``chunk_index`` metadata.
        answer: The answer shown to the user. When given, files holding one
            of its anchors are exempt from the score rule (#234); ``None``
            applies the score rule alone.
        question: The question asked; its own words are never anchors.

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
    anchors = answer_anchors(answer, question) if answer else []
    first, *rest = citations
    if anchors:
        # The answer names its facts: a further file is cited only when it
        # holds one, whatever its score (#284). A near neighbour inside the
        # margin that holds none of them was not used.
        kept = [c for c in rest if _bears_answer(c, anchors)]
    else:
        kept = [c for c in rest if _is_strong_enough(c.source.score, best_score)]
    return [first.source, *(c.source for c in kept)]
