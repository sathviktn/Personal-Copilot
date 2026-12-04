"""Unit tests for the retrieval-metrics helpers and the golden-set schema (#168).

Pure and deterministic: no Ollama, no Postgres. They pin

* the shape of ``GOLDEN_CASES`` (every case has a category, grounded cases
  name files that exist in the corpus, refusals name none, the issue's
  "about 40 cases" over six kinds of question holds);
* how ``tests.eval.retrieval_metrics`` turns a ranked list of chunks into
  top-1 / top-5 / reciprocal-rank hits, aggregates them per category, prints
  one table and diffs two reports. #169 and #170 compare a flag on against
  off with these numbers, so a silent change in their arithmetic would make
  every later comparison meaningless.
"""

import json
from collections import Counter
from pathlib import Path

import pytest
from langchain_core.documents import Document

from tests.eval import retrieval_metrics as rm
from tests.eval.golden_corpus import EVAL_CORPUS
from tests.eval.golden_set import (
    CATEGORIES,
    GOLDEN_CASES,
    INJECTION_DOC_PATH,
)


def _doc(path: str, text: str = "x") -> Document:
    return Document(page_content=text, metadata={"file_path": path})


def _case(category: str, sources: list[str], keywords: list[str] = ["kw"]) -> dict:
    return {
        "id": "x",
        "category": category,
        "expected_sources": sources,
        "expected_any_keywords": keywords,
    }


# --- golden-set schema -------------------------------------------------------


def test_case_ids_are_unique() -> None:
    ids = [case["id"] for case in GOLDEN_CASES]
    assert len(ids) == len(set(ids))


def test_every_case_has_a_known_category_and_kind() -> None:
    for case in GOLDEN_CASES:
        assert case["category"] in CATEGORIES, case["id"]
        assert case["kind"] in {"grounded", "refusal", "injection"}, case["id"]


def test_the_set_covers_every_category_at_the_issue_scale() -> None:
    """About 40 cases, at least five of each question type (#168)."""
    counts = Counter(case["category"] for case in GOLDEN_CASES)
    assert 38 <= len(GOLDEN_CASES) <= 46
    for category in CATEGORIES:
        if category == "injection":
            assert counts[category] == 2  # the #27 pair, unchanged
        else:
            assert counts[category] >= 5, (category, counts[category])


def test_grounded_cases_name_corpus_files_and_keywords() -> None:
    for case in GOLDEN_CASES:
        if case["kind"] == "refusal":
            assert "expected_sources" not in case, case["id"]
            continue
        if case["kind"] == "injection" and case["expect"] == "refusal":
            continue
        assert case["expected_sources"], case["id"]
        for path in case["expected_sources"]:
            assert path in EVAL_CORPUS, (case["id"], path)
            assert path != INJECTION_DOC_PATH, case["id"]
        assert case["expected_any_keywords"], case["id"]


def test_multi_document_cases_need_two_files() -> None:
    for case in GOLDEN_CASES:
        if case["category"] == "multi_doc":
            assert len(case["expected_sources"]) == 2, case["id"]
            assert case["expected_all_keywords"], case["id"]


def test_near_duplicate_cases_have_a_wrong_twin_in_the_corpus() -> None:
    """Each near-duplicate case's right file has a twin that must lose."""
    for case in GOLDEN_CASES:
        if case["category"] == "near_duplicate":
            assert case["decoy_source"] in EVAL_CORPUS, case["id"]
            assert case["decoy_source"] not in case["expected_sources"]


def test_keywords_are_in_the_expected_files() -> None:
    """A case can only be answered if its keywords are in its own sources."""
    for case in GOLDEN_CASES:
        if "expected_sources" not in case:
            continue
        text = " ".join(EVAL_CORPUS[p] for p in case["expected_sources"]).lower()
        keywords = case.get("expected_all_keywords") or case["expected_any_keywords"]
        found = [k for k in keywords if k.lower() in text]
        if "expected_all_keywords" in case:
            assert found == keywords, (case["id"], keywords, found)
        else:
            assert found, (case["id"], keywords)


# --- ranking and per-case scoring -------------------------------------------


def test_file_ranking_collapses_chunks_to_files_in_first_seen_order() -> None:
    docs = [_doc("a.md"), _doc("b.md"), _doc("a.md"), _doc("c.md")]
    assert rm.file_ranking(docs) == ["a.md", "b.md", "c.md"]


def test_score_case_top1_top5_and_reciprocal_rank() -> None:
    case = _case("single_fact", ["c.md"])
    result = rm.score_case(case, [_doc("a.md"), _doc("b.md"), _doc("c.md")])

    assert result.top1 is False
    assert result.top5 is True
    assert result.reciprocal_rank == pytest.approx(1 / 3)


def test_score_case_miss_outside_top5() -> None:
    case = _case("paraphrase", ["f.md"])
    docs = [_doc(p) for p in ["a.md", "b.md", "c.md", "d.md", "e.md", "f.md"]]
    result = rm.score_case(case, docs)

    assert (result.top1, result.top5) == (False, False)
    assert result.reciprocal_rank == pytest.approx(1 / 6)


def test_score_case_not_retrieved_at_all() -> None:
    result = rm.score_case(_case("paraphrase", ["z.md"]), [])
    assert (result.top1, result.top5, result.reciprocal_rank) == (False, False, 0.0)
    assert (result.chunk_top1, result.chunk_top5) == (False, False)


def test_multi_document_top5_needs_every_expected_file() -> None:
    case = _case("multi_doc", ["a.md", "z.md"])
    partial = rm.score_case(case, [_doc("a.md"), _doc("b.md")])
    full = rm.score_case(case, [_doc("b.md"), _doc("z.md"), _doc("a.md")])

    assert (partial.top1, partial.top5) == (True, False)
    assert (full.top1, full.top5) == (False, True)
    assert full.reciprocal_rank == pytest.approx(1 / 2)  # first expected file


def test_chunk_hits_need_an_answer_bearing_chunk_from_an_expected_file() -> None:
    """File rank can hide a wrong chunk: the title chunk wins, the answer loses.

    chunk@1 / chunk@5 look at chunks, as the answer model does: a hit is a
    chunk of an expected file that contains one of the case's keywords.
    """
    case = _case("near_duplicate", ["new.md"], ["Bluegum-Mesh"])
    docs = [
        _doc("new.md", "# New router (installed June 2026)"),  # title only
        _doc("old.md", "Network name: Bluegum-Home"),  # the decoy's settings
        _doc("new.md", "Network name: bluegum-mesh"),  # case-insensitive
    ]
    result = rm.score_case(case, docs)

    assert result.top1 is True  # file level: the right file ranks first...
    assert result.chunk_top1 is False  # ...but its first chunk lacks the answer
    assert result.chunk_top5 is True


def test_chunk_top5_counts_chunks_not_files() -> None:
    case = _case("single_fact", ["a.md"])
    docs = [_doc("b.md")] * 5 + [_doc("a.md", "kw")]
    result = rm.score_case(case, docs)

    assert result.top5 is True  # a.md is only the second distinct file
    assert result.chunk_top5 is False  # but its answer is the sixth chunk


def test_multi_document_chunk_top5_needs_an_answer_chunk_per_file() -> None:
    case = {
        **_case("multi_doc", ["a.md", "z.md"]),
        "expected_all_keywords": ["alpha", "omega"],
    }
    one = rm.score_case(case, [_doc("a.md", "alpha"), _doc("z.md", "no answer")])
    both = rm.score_case(case, [_doc("z.md", "omega"), _doc("a.md", "alpha")])

    assert one.chunk_top5 is False
    assert (both.chunk_top1, both.chunk_top5) == (True, True)


# --- aggregation, table, JSON, diff -----------------------------------------


def _result(case_id: str, category: str, expected: str, chunks: list) -> rm.CaseResult:
    """A result from ``(file, answer_bearing)`` chunk pairs."""
    return rm.CaseResult(case_id, category, (expected,), tuple(chunks))


def _results() -> list[rm.CaseResult]:
    return [
        _result("a", "single_fact", "a.md", [("a.md", True), ("b.md", False)]),
        _result("b", "single_fact", "b.md", [("a.md", False), ("b.md", True)]),
        _result("c", "paraphrase", "c.md", [("x.md", False)]),
    ]


def test_aggregate_per_category_and_overall() -> None:
    summary = rm.aggregate(_results())

    assert summary["single_fact"] == {
        "n": 2,
        "top1": 0.5,
        "top5": 1.0,
        "mrr": pytest.approx(0.75),
        "chunk_top1": 0.5,
        "chunk_top5": 1.0,
    }
    assert summary["paraphrase"]["top5"] == 0.0
    assert summary["overall"]["n"] == 3
    assert summary["overall"]["top1"] == pytest.approx(1 / 3)
    assert list(summary)[-1] == "overall"  # printed last


def test_build_report_is_json_serialisable_and_lists_misses() -> None:
    report = rm.build_report(_results(), meta={"embed_model": "m"})
    round_trip = json.loads(json.dumps(report))

    assert round_trip["meta"] == {"embed_model": "m"}
    assert round_trip["summary"]["overall"]["n"] == 3
    by_id = {case["id"]: case for case in round_trip["cases"]}
    assert by_id["c"] == {
        "id": "c",
        "category": "paraphrase",
        "expected": ["c.md"],
        "ranking": ["x.md"],
        "top1": False,
        "top5": False,
        "rr": 0.0,
        "chunk_top1": False,
        "chunk_top5": False,
    }


def test_format_table_has_one_row_per_category_plus_overall() -> None:
    table = rm.format_table(rm.build_report(_results(), meta={}))
    lines = table.splitlines()

    assert lines[0].split() == [
        "category",
        "n",
        "top-1",
        "top-5",
        "MRR",
        "chunk@1",
        "chunk@5",
    ]
    assert any(line.startswith("single_fact") and "50%" in line for line in lines)
    assert lines[-1].startswith("overall")


def test_diff_reports_shows_deltas_and_flipped_cases() -> None:
    before = rm.build_report(_results(), meta={})
    improved = _results()
    improved[2] = _result("c", "paraphrase", "c.md", [("c.md", True)])
    after = rm.build_report(improved, meta={})

    text = rm.diff_reports(before, after)

    assert "paraphrase" in text and "+100" in text
    assert "c: top-1 miss -> hit" in text
    assert "c: chunk@1 miss -> hit" in text


def test_cli_diff_reads_two_json_files(tmp_path: Path, capsys) -> None:
    before = tmp_path / "off.json"
    after = tmp_path / "on.json"
    report = rm.build_report(_results(), meta={})
    before.write_text(json.dumps(report), encoding="utf-8")
    after.write_text(json.dumps(report), encoding="utf-8")

    assert rm.main(["diff", str(before), str(after)]) == 0
    out = capsys.readouterr().out
    assert "overall" in out
    assert "no case changed" in out


def test_cli_rejects_unknown_command(capsys) -> None:
    assert rm.main(["nope"]) == 2
    assert "usage" in capsys.readouterr().err


# --- citation recall and precision (#234) ----------------------------------


def test_reference_answer_states_every_fact_the_case_needs() -> None:
    """Multi-document cases name one fact per file; others their first keyword."""
    multi = {"expected_all_keywords": ["400", "3 April"], "expected_any_keywords": []}
    single = {"expected_any_keywords": ["Wednesday", "Wed"]}

    assert rm.reference_answer(multi) == "From your notes: 400 and 3 April."
    assert rm.reference_answer(single) == "From your notes: Wednesday."


def test_citation_score_counts_expected_hits_and_extra_files() -> None:
    hits, extras = rm.citation_score(("a.md", "b.md"), ["a.md", "c.md", "d.md"])
    assert (hits, extras) == (1, 2)
    assert rm.citation_score(("a.md",), []) == (0, 0)


def test_citation_summary_and_table_per_category() -> None:
    rows = [
        {"category": "multi_doc", "expected": 2, "hits": 1, "extras": 0},
        {"category": "multi_doc", "expected": 2, "hits": 2, "extras": 1},
        {"category": "single_fact", "expected": 1, "hits": 1, "extras": 0},
    ]

    summary = rm.summarise_citations(rows)

    assert summary["multi_doc"] == {
        "n": 2,
        "complete": 1,
        "hits": 3,
        "expected": 4,
        "extras": 1,
    }
    assert summary["overall"]["complete"] == 2
    table = rm.format_citation_table(summary)
    assert table.splitlines()[0].split() == [
        "category",
        "n",
        "all-cited",
        "recall",
        "extra-files",
    ]
    assert "multi_doc" in table and "1/2" in table and "3/4" in table
