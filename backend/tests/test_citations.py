"""Citation building for ``POST /query`` responses (#157).

What the model reads and what the UI shows as a citation are separate
decisions. These tests pin the citation side only: one card per file,
weak files dropped by one documented rule, and wiki-routed answers
pointing at the user's original documents instead of generated pages.

The fixtures reproduce the three examples from the 2026-12-04 end-to-end
pass on the real app (5-file corpus, real ``qwen3:14b``). Where the issue
gave a percentage it is used verbatim; the two ``atlas-retro.md`` scores
were not recorded, so plausible values are used.
"""

import pytest
from langchain_core.documents import Document


def _doc(
    file_path: str, score: float | None, chunk_index: int = 0, **extra
) -> Document:
    """A retrieved chunk as ``RetrievalService`` returns it."""
    metadata = {
        "file_path": file_path,
        "namespace": extra.pop("namespace", "raw"),
        "page_number": extra.pop("page_number", 1),
        "chunk_index": chunk_index,
        "score": score,
    }
    return Document(page_content="chunk text", metadata=metadata)


@pytest.fixture(autouse=True)
def _pin_thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin both thresholds so the tests do not depend on a developer's env."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "retrieval_min_score", 0.5)
    monkeypatch.setattr(settings, "citation_score_margin", 0.15)


def _paths(sources) -> list[str]:
    return [s.file_path for s in sources]


# --- Example 1: "What is the approved budget for Project Atlas?" ----------


def test_budget_question_collapses_duplicate_files_to_one_card_each() -> None:
    """Five chunk cards (3 + 2) become two file cards, best score kept."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("projects/atlas-migration.md", 0.64, chunk_index=2),
        _doc("projects/atlas-migration.md", 0.55, chunk_index=0),
        _doc("projects/atlas-migration.md", 0.54, chunk_index=5),
        _doc("projects/atlas-retro.md", 0.52, chunk_index=1),
        _doc("projects/atlas-retro.md", 0.50, chunk_index=3),
    ]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["projects/atlas-migration.md", "projects/atlas-retro.md"]
    migration, retro = sources
    assert migration.score == pytest.approx(0.64)
    assert migration.passages == 3
    # The surviving row describes the best passage, not the first seen.
    assert migration.chunk_index == 2
    assert retro.score == pytest.approx(0.52)
    assert retro.passages == 2


# --- Example 2: "Did Atlas finish over or under budget?" ------------------


def test_over_under_budget_drops_unrelated_files_below_min_score() -> None:
    """learning-rust (45 %) and coffee-brewing (40 %) were keyword-leg hits."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("projects/atlas-retro.md", 0.61),
        _doc("projects/atlas-migration.md", 0.57),
        _doc("notes/learning-rust.txt", 0.45),
        _doc("notes/coffee-brewing.md", 0.40),
    ]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["projects/atlas-retro.md", "projects/atlas-migration.md"]


# --- Example 3: a coffee question cited atlas-migration (39 %) -------------


def test_coffee_question_drops_atlas_citation() -> None:
    from app.services.citations import citations_from_documents

    docs = [
        _doc("notes/coffee-brewing.md", 0.71),
        _doc("notes/coffee-brewing.md", 0.66, chunk_index=1),
        _doc("projects/atlas-migration.md", 0.39),
    ]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["notes/coffee-brewing.md"]
    assert sources[0].passages == 2


# --- The rule's edges --------------------------------------------------------


def test_file_more_than_margin_under_the_best_is_dropped() -> None:
    """Above the floor is not enough when the best hit is much stronger."""
    from app.services.citations import citations_from_documents

    docs = [_doc("a.md", 0.90), _doc("b.md", 0.76), _doc("c.md", 0.74)]

    # 0.90 - 0.15 = 0.75: b survives, c does not.
    assert _paths(citations_from_documents(docs)) == ["a.md", "b.md"]


def test_top_hit_is_never_dropped_even_below_min_score() -> None:
    """A keyword-only top hit (low cosine) still gets its card."""
    from app.services.citations import citations_from_documents

    docs = [_doc("zephyr.md", 0.31), _doc("other.md", 0.20)]

    assert _paths(citations_from_documents(docs)) == ["zephyr.md"]


def test_sources_keep_the_retrievers_order_not_raw_score() -> None:
    """Retrieval order is the relevance judgement; cosine is one input to it.

    Hybrid RRF ranks a keyword match first even when its cosine is lower,
    and current-chat uploads are prioritised; re-sorting by cosine would
    undo both (the golden gate asserts the expected file is cited first).
    """
    from app.services.citations import citations_from_documents

    docs = [_doc("b.md", 0.60), _doc("a.md", 0.70), _doc("b.md", 0.72)]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["b.md", "a.md"]
    assert sources[0].score == pytest.approx(0.72)


def test_margin_is_measured_from_the_best_score_not_the_top_rank() -> None:
    """A low-cosine keyword top hit must not lower the bar for the rest."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("learning/rag-notes.md", 0.35),  # keyword leg ranked it first
        _doc("inbox/forwarded-email.md", 0.80),
        _doc("notes/coffee-brewing.md", 0.60),  # 0.80 - 0.15 = 0.65 floor
    ]

    assert _paths(citations_from_documents(docs)) == [
        "learning/rag-notes.md",
        "inbox/forwarded-email.md",
    ]


def test_unscored_documents_are_kept_in_rank_order() -> None:
    """No score means no evidence to drop on."""
    from app.services.citations import citations_from_documents

    docs = [_doc("unscored.md", None), _doc("scored.md", 0.8)]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["unscored.md", "scored.md"]
    assert sources[0].score is None


def test_no_documents_means_no_citations() -> None:
    from app.services.citations import citations_from_documents

    assert citations_from_documents([]) == []


# --- Wiki origin mapping -----------------------------------------------------


def test_wiki_chunks_cite_the_original_document() -> None:
    """``wiki/projects/atlas-migration.md`` was compiled from the raw file."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("wiki/projects/atlas-migration.md", 0.70, namespace="wiki"),
        _doc("wiki/projects/atlas-migration.md", 0.62, 1, namespace="wiki"),
        _doc("wiki/projects/atlas-retro.md", 0.60, namespace="wiki"),
    ]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["projects/atlas-migration.md", "projects/atlas-retro.md"]
    assert all(s.namespace == "wiki" for s in sources)
    assert sources[0].passages == 2
    # Wiki page/chunk numbers point into the generated page, not the
    # user's file, so they must not be passed off as locations in it.
    assert sources[0].chunk_index is None
    assert sources[0].page_number is None


def test_wiki_and_raw_passages_of_one_file_share_a_card() -> None:
    from app.services.citations import citations_from_documents

    docs = [
        _doc("wiki/projects/atlas-migration.md", 0.66, namespace="wiki"),
        _doc("projects/atlas-migration.md", 0.61),
    ]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["projects/atlas-migration.md"]
    assert sources[0].passages == 2


def test_wiki_index_is_omitted_when_an_original_is_cited() -> None:
    """The corpus index has no single origin document."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("wiki/index.md", 0.80, namespace="wiki"),
        _doc("wiki/projects/atlas-migration.md", 0.70, namespace="wiki"),
    ]

    assert _paths(citations_from_documents(docs)) == ["projects/atlas-migration.md"]


def test_wiki_index_is_kept_when_it_is_the_only_source() -> None:
    """Better a generated page than an answer with no citation at all."""
    from app.services.citations import citations_from_documents

    docs = [_doc("wiki/index.md", 0.80, namespace="wiki")]

    sources = citations_from_documents(docs)

    assert _paths(sources) == ["wiki/index.md"]
    assert sources[0].namespace == "wiki"
