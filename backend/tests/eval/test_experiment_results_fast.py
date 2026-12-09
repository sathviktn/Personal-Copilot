"""Fast tests for turning one experiment run into a result file (#290).

Fake answers, verdicts and Ollama payloads in; the result dict out. No
Ollama, no database.
"""

import json
from pathlib import Path

import pytest

from tests.eval import experiment_results as er
from tests.eval.answer_checks import REFUSAL
from tests.eval.experiment_config import ExperimentConfig
from tests.eval.golden_set import GOLDEN_CASES

CASES = {case["id"]: case for case in GOLDEN_CASES}
CONFIG = ExperimentConfig(
    name="baseline",
    chat_model="qwen3:14b",
    embedding_model="nomic-embed-text",
    chunk_size=400,
    chunk_overlap=50,
    modes=("fast",),
)


def _correct(case: dict) -> tuple[str, list[str]]:
    """An answer that passes the deterministic checks for ``case``."""
    if case["kind"] == "refusal" or case.get("expect") == "refusal":
        return REFUSAL, []
    facts = case.get("expected_all_keywords") or case["expected_any_keywords"][:1]
    return " and ".join(facts), list(case.get("expected_sources", []))


def _records(wrong: set[str] = frozenset(), seconds: float = 2.0) -> list:
    records = []
    for index, case in enumerate(GOLDEN_CASES):
        answer, cited = _correct(case)
        if case["id"] in wrong:
            answer, cited = "Something else.", []
        records.append(er.record_answer(case, answer, cited, seconds + index / 10, 1.0))
    return records


def test_record_answer_applies_the_shared_checks() -> None:
    case = CASES["project-stack"]

    good = er.record_answer(case, "pgvector", ["projects/personal-copilot.md"], 3, 1)
    bad = er.record_answer(case, REFUSAL, [], 3, 1)

    assert good.passed and good.failures == ()
    assert not bad.passed and bad.failures == ("refused a grounded question",)


def test_answer_summary_counts_each_kind_and_names_failures() -> None:
    summary = er.answer_summary(_records(wrong={"project-stack", "injection-refusal"}))

    assert summary["correct"] == 40
    assert summary["total"] == 42
    assert (summary["grounded_correct"], summary["grounded_total"]) == (31, 32)
    assert (summary["refusals_correct"], summary["refusals_total"]) == (8, 8)
    assert (summary["injection_correct"], summary["injection_total"]) == (1, 2)
    assert summary["failed_cases"] == ["project-stack", "injection-refusal"]


@pytest.mark.parametrize(
    ("values", "fraction", "expected"),
    [
        ([5.0], 0.9, 5.0),
        ([1.0, 2.0, 3.0, 4.0], 0.5, 2.5),
        ([4.0, 1.0, 3.0, 2.0], 0.5, 2.5),  # order does not matter
        ([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0], 0.9, 9.1),
        ([0.0, 10.0], 1.0, 10.0),
    ],
)
def test_percentile_interpolates_linearly(values, fraction, expected) -> None:
    assert er.percentile(values, fraction) == pytest.approx(expected)


def test_percentile_of_nothing_is_an_error() -> None:
    with pytest.raises(ValueError):
        er.percentile([], 0.5)


def test_timing_summary_rounds_to_tenths() -> None:
    records = [
        er.record_answer(CASES["role"], "x", [], total, first)
        for total, first in [(4.0, 2.0), (5.04, 3.0), (9.0, 2.5)]
    ]

    timing = er.timing_summary(records)

    assert timing == {
        "median_seconds": 5.0,
        "p90_seconds": 8.2,
        "median_first_token_seconds": 2.5,
    }


def test_judge_summary_counts_scores_passes_and_failures_to_score() -> None:
    verdicts = [
        er.JudgeVerdict("a", 1.0),
        er.JudgeVerdict("b", 0.5),
        er.JudgeVerdict("c", 0.75),
        er.JudgeVerdict("d", None, "timed out"),
    ]

    summary = er.judge_summary(verdicts)

    assert summary["model"] == er.JUDGE_MODEL == "qwen3:14b"
    assert summary["thinking"] is False
    assert summary["scored"] == 3
    assert summary["passed"] == 2
    assert summary["mean"] == 0.75
    assert summary["failures_to_score"] == 1


def test_judge_summary_when_the_judge_was_skipped() -> None:
    summary = er.judge_summary(None)

    assert summary["scored"] == 0
    assert summary["mean"] is None
    assert summary["skipped"] is True


def test_retrieval_summary_takes_overall_and_misses() -> None:
    report = {
        "summary": {
            "single_fact": {"n": 1, "top1": 1.0},
            "overall": {
                "n": 2,
                "top1": 0.5,
                "top5": 1.0,
                "mrr": 0.75,
                "chunk_top1": 0.5,
                "chunk_top5": 1.0,
            },
        },
        "cases": [
            {"id": "a", "top1": True, "chunk_top1": False},
            {"id": "b", "top1": False, "chunk_top1": True},
        ],
    }

    summary = er.retrieval_summary(report)

    assert summary == {
        "cases": 2,
        "top1": 0.5,
        "top5": 1.0,
        "mrr": 0.75,
        "chunk_top1": 0.5,
        "chunk_top5": 1.0,
        "top1_misses": ["b"],
        "chunk_top1_misses": ["a"],
    }


def test_parse_sse_reads_event_and_json_data() -> None:
    lines = [
        "event: status",
        'data: {"stage": "searching"}',
        "",
        "event: token",
        'data: {"text": "Hi"}',
        "",
        "event: done",
        'data: {"answer": "Hi", "sources": []}',
        "",
    ]

    events = list(er.parse_sse(lines))

    assert events == [
        ("status", {"stage": "searching"}),
        ("token", {"text": "Hi"}),
        ("done", {"answer": "Hi", "sources": []}),
    ]


def test_parse_sse_ignores_comments_and_an_unterminated_tail() -> None:
    lines = [": keep-alive", "event: token", 'data: {"text": "a"}', "", "event: x"]

    assert list(er.parse_sse(lines)) == [("token", {"text": "a"})]


def test_model_bytes_matches_with_or_without_the_latest_tag() -> None:
    tags = {
        "models": [
            {"name": "qwen3:14b", "size": 9_300_000_000},
            {"name": "nomic-embed-text:latest", "size": 274_000_000},
        ]
    }

    assert er.model_bytes(tags, "qwen3:14b") == 9_300_000_000
    assert er.model_bytes(tags, "nomic-embed-text") == 274_000_000
    assert er.model_bytes(tags, "missing:1b") is None


def test_loaded_bytes_sums_every_loaded_model() -> None:
    ps = {"models": [{"name": "a", "size": 10}, {"name": "b", "size": 5}]}

    assert er.loaded_bytes(ps) == 15
    assert er.loaded_bytes({"models": []}) == 0


def _result(**overrides) -> dict:
    values = {
        "config": CONFIG,
        "mode": "fast",
        "records": _records(wrong={"fig-schedule"}),
        "judge": er.judge_summary([er.JudgeVerdict("role", 1.0)]),
        "verdicts": {"role": er.JudgeVerdict("role", 1.0)},
        "retrieval": {"cases": 34, "top1": 0.9},
        "ingest_seconds": 41.2,
        "runtime": {
            "date": "2026-12-09",
            "code_version": "abc1234",
            "ollama_version": "0.40.19",
            "chat_model_bytes": 9_300_000_000,
            "embedding_model_bytes": 274_000_000,
            "peak_loaded_bytes": 11_000_000_000,
        },
    }
    return er.build_result(**(values | overrides))


def test_build_result_has_the_stable_top_level_fields() -> None:
    result = _result()

    assert list(result) == [
        "schema_version",
        "config",
        "mode",
        "run",
        "answers",
        "retrieval",
        "faithfulness",
        "speed",
        "cost",
        "cases",
    ]
    assert result["schema_version"] == er.SCHEMA_VERSION
    assert result["config"]["name"] == "baseline"
    assert "modes" not in result["config"]  # a result is one mode
    assert result["run"]["code_version"] == "abc1234"
    assert result["speed"]["ingest_seconds"] == 41.2
    assert result["cost"]["peak_loaded_bytes"] == 11_000_000_000
    json.dumps(result)  # must serialise as is


def test_build_result_keeps_failed_answers_and_every_case_verdict() -> None:
    result = _result()

    cases = {case["id"]: case for case in result["cases"]}
    assert len(cases) == 42
    assert cases["fig-schedule"]["passed"] is False
    assert cases["fig-schedule"]["answer"] == "Something else."
    assert "answer" not in cases["role"]  # passing answers are not stored
    assert cases["role"]["faithfulness"] == 1.0
    assert cases["hardware"]["faithfulness"] is None


def test_result_file_name_is_config_and_mode(tmp_path: Path) -> None:
    assert (
        er.result_file(tmp_path, "baseline", "high") == tmp_path / "baseline-high.json"
    )
