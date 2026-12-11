"""Fast tests for the generated "Experiments" table (#290).

Fake result files in, Markdown out; plus the check that the block committed
in ``docs/evaluation.md`` matches the committed result files, so nobody can
edit the table by hand or forget to regenerate it. No Ollama, no database.
"""

import json
from pathlib import Path

import pytest

from tests.eval import experiment_table as et


def _result(name="baseline", mode="fast", **overrides) -> dict:
    result = {
        "schema_version": 1,
        "config": {
            "name": name,
            "chat_model": "qwen3:14b",
            "embedding_model": "nomic-embed-text",
            "chunk_size": 400,
            "chunk_overlap": 50,
        },
        "mode": mode,
        "run": {
            "date": "2026-12-09",
            "code_version": "abc1234",
            "ollama_version": "0.40.19",
            "load_average": {"start": 2.1, "end": 3.44},
            "quiet_gate": {
                "threshold": 4.0,
                "max_wait_seconds": 900.0,
                "met": True,
                "waited_seconds": 0.0,
                "load": 2.1,
            },
        },
        "answers": {
            "correct": 40,
            "total": 42,
            "refusals_correct": 8,
            "refusals_total": 8,
            "injection_correct": 2,
            "injection_total": 2,
            "failed_cases": ["fig-schedule", "vehicle-cover-rollover"],
        },
        "retrieval": {
            "top1": 0.9412,
            "top5": 1.0,
            "mrr": 0.9608,
            "chunk_top1": 0.8235,
            "chunk_top5": 1.0,
        },
        "faithfulness": {
            "skipped": False,
            "scored": 32,
            "passed": 30,
            "mean": 0.93,
            "failures_to_score": 0,
        },
        "speed": {
            "median_seconds": 4.7,
            "p90_seconds": 7.9,
            "median_first_token_seconds": 2.7,
            "ingest_seconds": 41.25,
        },
        "cost": {
            "chat_model_bytes": 9_276_198_565,
            "embedding_model_bytes": 274_302_450,
            "peak_loaded_bytes": 10_951_000_000,
        },
        "cases": [],
    }
    for key, value in overrides.items():
        result[key] = result[key] | value
    return result


def _write_runs(directory: Path, results: list[dict]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for result in results:
        name = f"{result['config']['name']}-{result['mode']}.json"
        (directory / name).write_text(json.dumps(result), encoding="utf-8")
    return directory


def test_full_table_has_every_issue_column() -> None:
    header = et.render_table([_result()]).splitlines()[0]

    for column in (
        "Config",
        "Chat model",
        "Thinking",
        "Embedding",
        "Chunk",
        "Mode",
        "Correct",
        "Refusals",
        "Injection",
        "Failed cases",
        "top-1",
        "top-5",
        "MRR",
        "chunk@1",
        "chunk@5",
        "Judge",
        "Judge failed",
        "Median",
        "p90",
        "First token",
        "Ingest",
        "Load",
        "Download",
        "Memory",
        "Date",
        "Code",
        "Ollama",
    ):
        assert f"| {column} |" in header, column


def test_full_table_row_formats_each_value() -> None:
    row = et.render_table([_result()]).splitlines()[2]

    assert row == (
        "| baseline | qwen3:14b | off | nomic-embed-text | 400 / 50 | Fast "
        "| 40/42 | 8/8 | 2/2 | fig-schedule, vehicle-cover-rollover "
        "| 94% | 100% | 0.96 | 82% | 100% "
        "| 0.93 (30/32) | 0 "
        "| 4.7 s | 7.9 s | 2.7 s | 41.2 s | 2.1 → 3.4 "
        "| 9.3 GB | 11.0 GB "
        "| 2026-12-09 | abc1234 | 0.40.19 |"
    )


def test_no_failures_and_a_skipped_judge_read_plainly() -> None:
    result = _result(
        answers={"correct": 42, "failed_cases": []},
        faithfulness={"skipped": True, "scored": 0, "mean": None},
    )

    row = et.render_table([result]).splitlines()[2]

    assert "| none |" in row
    assert "| skipped |" in row


def test_missing_cost_reads_as_unknown() -> None:
    result = _result(cost={"chat_model_bytes": None, "peak_loaded_bytes": None})

    row = et.render_table([result]).splitlines()[2]

    assert "| ? | ? |" in row


def test_thinking_column_reads_on_for_a_thinking_configuration() -> None:
    result = _result(config={"thinking": True})

    assert "| qwen3:14b | on |" in et.render_table([result]).splitlines()[2]


def test_load_marks_a_row_whose_gate_timed_out() -> None:
    result = _result()
    result["run"]["quiet_gate"]["met"] = False

    row = et.render_table([result]).splitlines()[2]

    assert "| 2.1 → 3.4 (not quiet) |" in row


def test_load_of_a_row_recorded_before_the_gate_says_so() -> None:
    result = _result()
    del result["run"]["quiet_gate"]

    row = et.render_table([result]).splitlines()[2]

    assert "| 2.1 → 3.4 (no gate) |" in row


def test_load_unknown_when_the_row_has_none() -> None:
    result = _result()
    del result["run"]["load_average"]

    row = et.render_table([result]).splitlines()[2]

    assert "| 41.2 s | ? |" in row


def test_block_explains_the_load_column() -> None:
    block = et.render_block([_result()])

    assert "1-minute load average" in block
    assert "not quiet" in block


def test_rows_sort_baseline_first_then_name_then_mode_order() -> None:
    results = [
        _result("small-chunks", "fast"),
        _result("baseline", "high"),
        _result("baseline", "fast"),
        _result("baseline", "medium"),
    ]

    rows = et.render_table(et.sort_results(results)).splitlines()[2:]

    assert [r.split(" | ")[0].strip("| ") for r in rows] == [
        "baseline",
        "baseline",
        "baseline",
        "small-chunks",
    ]
    assert [r.split(" | ")[5] for r in rows] == ["Fast", "Medium", "High", "Fast"]


def test_short_table_is_the_readme_summary() -> None:
    lines = et.render_short_table([_result()]).splitlines()

    assert lines[0] == (
        "| Chat model | Thinking | Embedding | Chunk | Mode | Correct | Median "
        "| Memory |"
    )
    assert lines[2] == (
        "| qwen3:14b | off | nomic-embed-text | 400 / 50 | Fast | 40/42 | 4.7 s "
        "| 11.0 GB |"
    )


def test_block_names_the_constant_judge_and_the_source() -> None:
    block = et.render_block([_result()])

    assert "qwen3:14b" in block.splitlines()[0] or "qwen3:14b" in block
    assert "thinking off" in block
    assert "make experiments-table" in block


def test_block_without_results_says_so() -> None:
    assert "No experiment has been recorded yet." in et.render_block([])


def test_replace_block_swaps_only_the_marked_text() -> None:
    doc = f"intro\n{et.START}\nold table\n{et.END}\noutro\n"

    updated = et.replace_block(doc, "new table")

    assert updated == f"intro\n{et.START}\nnew table\n{et.END}\noutro\n"


def test_replace_block_refuses_a_document_without_markers() -> None:
    with pytest.raises(ValueError, match="marker"):
        et.replace_block("no markers here", "table")


def test_update_doc_writes_once_then_reports_current(tmp_path: Path) -> None:
    runs = _write_runs(tmp_path / "runs", [_result()])
    doc = tmp_path / "evaluation.md"
    doc.write_text(f"# Eval\n{et.START}\n{et.END}\n", encoding="utf-8")

    assert et.update_doc(doc, runs) is True
    assert et.update_doc(doc, runs) is False
    assert "| baseline |" in doc.read_text(encoding="utf-8")
    assert et.doc_is_current(doc, runs)


def test_doc_is_current_spots_a_hand_edit(tmp_path: Path) -> None:
    runs = _write_runs(tmp_path / "runs", [_result()])
    doc = tmp_path / "evaluation.md"
    doc.write_text(f"{et.START}\n{et.END}\n", encoding="utf-8")
    et.update_doc(doc, runs)

    doc.write_text(doc.read_text().replace("40/42", "41/42"), encoding="utf-8")

    assert not et.doc_is_current(doc, runs)


def test_load_results_refuses_a_newer_schema(tmp_path: Path) -> None:
    runs = _write_runs(tmp_path / "runs", [_result() | {"schema_version": 99}])

    with pytest.raises(ValueError, match="schema"):
        et.load_results(runs)


def test_cli_check_fails_when_out_of_date(tmp_path: Path, capsys) -> None:
    runs = _write_runs(tmp_path / "runs", [_result()])
    doc = tmp_path / "evaluation.md"
    doc.write_text(f"{et.START}\n{et.END}\n", encoding="utf-8")
    paths = ["--doc", str(doc), "--runs", str(runs)]

    assert et.main(["--check", *paths]) == 1
    assert et.main(paths) == 0
    assert et.main(["--check", *paths]) == 0
    assert et.main(["--short", *paths]) == 0
    assert "| Chat model |" in capsys.readouterr().out


def test_committed_table_matches_the_committed_result_files() -> None:
    """The block in docs/evaluation.md is generated, never hand-edited.

    Fix a failure with ``make experiments-table`` and commit the result.
    """
    assert et.doc_is_current(et.EVALUATION_DOC, et.RUNS_DIR), (
        "docs/evaluation.md 'Experiments' table is out of date: "
        "run `make experiments-table`"
    )
