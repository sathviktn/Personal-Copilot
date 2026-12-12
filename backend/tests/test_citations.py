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

from pathlib import Path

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
    return Document(page_content=extra.pop("text", "chunk text"), metadata=metadata)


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


# --- #234: a multi-document answer cites every file it used ---------------
#
# Golden case trip-savings-and-departure, as the real model answered it: the
# trip file ranks first, the budget file that holds "$400/month" scores more
# than the margin below it and was dropped, although the answer states it.


def _trip_savings_docs() -> list[Document]:
    return [
        _doc("travel/japan-trip-2027.md", 0.78, text="Flights depart 3 April 2027."),
        _doc("travel/japan-trip-2027.md", 0.71, 1, text="Ryokan in Kyoto."),
        _doc(
            "finance/household-budget.md",
            0.58,
            text="| Japan trip fund | $400/month |",
        ),
        _doc("health/running-log.md", 0.57, text="Long run 15.1 km on Sunday."),
    ]


TRIP_QUESTION = "How much do I save each month for the trip, and when do I fly?"


def test_answer_bearing_file_below_the_margin_is_cited() -> None:
    """The file holding a fact the answer states is cited despite its score."""
    from app.services.citations import citations_from_documents

    answer = "You put aside $400 a month for it and fly out on 3 April 2027."
    sources = citations_from_documents(
        _trip_savings_docs(), answer=answer, question=TRIP_QUESTION
    )

    assert _paths(sources) == [
        "travel/japan-trip-2027.md",
        "finance/household-budget.md",
    ]


def test_without_an_answer_the_score_rule_is_unchanged() -> None:
    """No answer given: the #157 rule alone, so the budget file is dropped."""
    from app.services.citations import citations_from_documents

    assert _paths(citations_from_documents(_trip_savings_docs())) == [
        "travel/japan-trip-2027.md"
    ]


def test_bystander_is_still_dropped_when_the_answer_does_not_use_it() -> None:
    """#157 holds: a file the answer never quotes stays out (0.57 here)."""
    from app.services.citations import citations_from_documents

    answer = "Your flights depart on 3 April 2027."
    sources = citations_from_documents(
        _trip_savings_docs(), answer=answer, question=TRIP_QUESTION
    )

    assert _paths(sources) == ["travel/japan-trip-2027.md"]


def test_words_copied_from_the_question_do_not_make_a_file_answer_bearing() -> None:
    """An anchor must come from the answer, not the question it repeats."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("work/services.md", 0.80, text="Worker restarts at queue depth 500."),
        _doc("notes/Kyoto.md", 0.55, text="Kyoto trip notes for April."),
    ]
    answer = "Unlike in Kyoto, the worker restarts once the queue passes 500."
    sources = citations_from_documents(
        docs, answer=answer, question="When does the worker in Kyoto restart?"
    )

    assert _paths(sources) == ["work/services.md"]


@pytest.mark.parametrize(
    ("answer", "passage", "bearing"),
    [
        ("It costs $912 a year.", "Premium: 912.00 AUD", True),
        ("Run `restart-worker` on the box.", "Command: restart-worker --all", True),
        ("You land at Narita.", "Arrive Narita airport, 2pm", True),
        ("It is 3 April.", "Room 13, floor 3", False),  # "3" alone is too short
        ("It is 400 a month.", "Version 1.400.2", False),  # inside a longer number
        ("It is 400 a month.", "Rate 400.5 per unit", False),  # a different number
        ("The answer is yes.", "Answer: The yes vote", False),  # sentence-initial
        # Calendar words anchor only with their number (#234 golden set:
        # "August" alone cited meeting notes headed "August 2026").
        ("It moved to 26 August.", "# Meeting notes, August 2026", False),
        ("It moved to 26 August.", "Launch: 26 August", True),
        ("You fly on 3 April.", "Depart 3 April 2027", True),
        ("The race is in May 2027.", "Goal race: May 2027", True),
        ("The race is in May 2027.", "Notes from May 2026", False),
    ],
)
def test_answer_anchors(answer: str, passage: str, bearing: bool) -> None:
    """Digits, joined identifiers and mid-sentence names anchor; filler does not."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("a.md", 0.90, text="unrelated first file"),
        _doc("b.md", 0.55, text=passage),
    ]
    sources = citations_from_documents(docs, answer=answer, question="What?")

    assert ("b.md" in _paths(sources)) is bearing


# --- #284: extra source cards for unrelated files -------------------------
#
# Five questions from the 2026-12-08 demo pass over the ten sample documents
# (Medium mode, fresh index, wiki not compiled). Every answer was right and
# came from one file, yet one or two unrelated files were cited as well. The
# scores are the ones the issue recorded; each passage is the whole sample
# file, as small files are one or two chunks. Two leaks:
#
# * a bare year ("2027", "2026") counted as a fact the answer states, so any
#   file mentioning the year was exempt from the score rule;
# * a near neighbour inside CITATION_SCORE_MARGIN was kept on score alone,
#   although no fact of the answer appears in it.

SAMPLES = Path(__file__).resolve().parents[2] / "examples" / "sample-documents"


def _sample(path: str, score: float) -> Document:
    """One sample document as a single retrieved passage."""
    return _doc(path, score, text=(SAMPLES / path).read_text(encoding="utf-8"))


ISSUE_284_CASES = [
    (
        "When does my car insurance renew?",
        "Your car insurance renews on 14 March 2027.",
        [("finance/car-insurance.md", 0.70), ("travel/japan-trip-2027.md", 0.49)],
    ),
    (
        "Where am I staying in Kyoto?",
        "In Kyoto you are staying at the Kamogawa Riverside Inn.",
        [
            ("travel/japan-trip-2027.md", 0.67),
            ("travel/packing-list.md", 0.60),
            ("health/goals-2027.md", 0.54),
        ],
    ),
    (
        "When is my flight to Tokyo?",
        "Your flight to Tokyo Narita leaves on 3 April 2027 at 10:40.",
        [
            ("travel/japan-trip-2027.md", 0.74),
            ("travel/packing-list.md", 0.61),
            ("health/goals-2027.md", 0.57),
        ],
    ),
    (
        "When is the Q3 launch?",
        "The Q3 launch is on 26 August 2026.",
        [("work/q3-launch-plan-final.md", 0.78), ("home/router-new.md", 0.51)],
    ),
    (
        "What time is lights out on weeknights?",
        "Lights out is by 10:30 on weeknights.",
        [("health/sleep-notes.md", 0.64), ("home/router-new.md", 0.57)],
    ),
]


@pytest.mark.parametrize(("question", "answer", "retrieved"), ISSUE_284_CASES)
def test_single_file_answers_cite_only_that_file(
    question: str, answer: str, retrieved: list[tuple[str, float]]
) -> None:
    """#284: the answering file alone, no unrelated cards."""
    from app.services.citations import citations_from_documents

    docs = [_sample(path, score) for path, score in retrieved]
    sources = citations_from_documents(docs, answer=answer, question=question)

    assert _paths(sources) == [retrieved[0][0]]


def test_a_bare_year_is_not_a_fact_of_the_answer() -> None:
    """ "2027" heads too many notes; inside a date it still counts."""
    from app.services.citations import answer_anchors

    texts = [a.text for a in answer_anchors("It renews on 14 March 2027.")]

    assert "2027" not in texts
    assert "14 March" in texts


def test_a_near_neighbour_without_an_answer_fact_is_dropped() -> None:
    """Inside the margin is not enough once the answer names its facts."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("a.md", 0.70, text="Lights out by 10:30."),
        _doc("b.md", 0.65, text="The router sits in the study."),
    ]
    sources = citations_from_documents(docs, answer="Lights out is by 10:30.")

    assert _paths(sources) == ["a.md"]


def test_without_answer_facts_the_score_rule_still_decides() -> None:
    """An answer with nothing specific in it keeps the #157 margin rule."""
    from app.services.citations import citations_from_documents

    docs = [
        _doc("a.md", 0.70, text="Water the fig every second week."),
        _doc("b.md", 0.65, text="Repot the fig in spring."),
    ]
    sources = citations_from_documents(docs, answer="water it every other week")

    assert _paths(sources) == ["a.md", "b.md"]
