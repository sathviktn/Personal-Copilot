"""Generate the "Experiments" table in ``docs/evaluation.md`` (#290).

Every experiment run leaves one JSON file in ``docs/experiments/runs/``
(``experiment_results.py``). This module rebuilds one Markdown table from
all of them and writes it between two HTML comment markers in
``docs/evaluation.md``. The block is never edited by hand: a fast test
(``test_experiment_table_fast.py``) fails when the committed block differs
from what the committed result files generate.

It can also print a short version (chat model, embedding, chunk, mode,
correct, median time, memory) for the README summary that the comparison
issues (#291-#293) add.

Usage, from ``backend/`` (``make experiments-table`` runs the first)::

    uv run python -m tests.eval.experiment_table           # rewrite the block
    uv run python -m tests.eval.experiment_table --check   # exit 1 if stale
    uv run python -m tests.eval.experiment_table --short   # print README table
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from tests.eval.experiment_config import EXPERIMENTS_DIR, REPO_ROOT
from tests.eval.experiment_results import JUDGE_MODEL, SCHEMA_VERSION
from tests.eval.golden_set import ANSWER_MODES

EVALUATION_DOC = REPO_ROOT / "docs" / "evaluation.md"
RUNS_DIR = EXPERIMENTS_DIR / "runs"

START = "<!-- experiments-table:start -->"
END = "<!-- experiments-table:end -->"

Row = dict[str, Any]


def _gb(value: int | None) -> str:
    """Bytes as decimal gigabytes, the unit ``ollama list`` prints."""
    return "?" if value is None else f"{value / 1e9:.1f} GB"


def _pct(rate: float) -> str:
    return f"{rate * 100:.0f}%"


def _judge(faithfulness: Row) -> str:
    """Mean score and passes of scored, e.g. ``0.93 (30/32)``."""
    if faithfulness.get("skipped") or faithfulness.get("mean") is None:
        return "skipped"
    return (
        f"{faithfulness['mean']:.2f} "
        f"({faithfulness['passed']}/{faithfulness['scored']})"
    )


def _load(run: Row) -> str:
    """1-minute load average at the start and end of the answer phase.

    Marked ``(not quiet)`` when the quiet gate (``quiet_gate.py``) timed out
    before the phase began, and ``(no gate)`` for rows recorded before the
    gate existed (#290), whose end load was also read after judging.
    """
    load = run.get("load_average")
    if not load:
        return "?"
    text = f"{load['start']:.1f} → {load['end']:.1f}"
    gate = run.get("quiet_gate")
    if gate is None:
        return f"{text} (no gate)"
    return text if gate["met"] else f"{text} (not quiet)"


def _of(answers: Row, key: str) -> str:
    return f"{answers[f'{key}_correct']}/{answers[f'{key}_total']}"


# Column header -> cell for one result. Order is the issue's column groups:
# configuration, answers, retrieval, faithfulness, speed, cost, provenance.
COLUMNS: dict[str, Callable[[Row], str]] = {
    "Config": lambda r: r["config"]["name"],
    "Chat model": lambda r: r["config"]["chat_model"],
    # Rows recorded before the field existed (#290) ran with thinking off.
    "Thinking": lambda r: "on" if r["config"].get("thinking") else "off",
    "Embedding": lambda r: r["config"]["embedding_model"],
    "Chunk": lambda r: f"{r['config']['chunk_size']} / {r['config']['chunk_overlap']}",
    "Mode": lambda r: r["mode"].capitalize(),
    "Correct": lambda r: f"{r['answers']['correct']}/{r['answers']['total']}",
    "Refusals": lambda r: _of(r["answers"], "refusals"),
    "Injection": lambda r: _of(r["answers"], "injection"),
    "Failed cases": lambda r: ", ".join(r["answers"]["failed_cases"]) or "none",
    "top-1": lambda r: _pct(r["retrieval"]["top1"]),
    "top-5": lambda r: _pct(r["retrieval"]["top5"]),
    "MRR": lambda r: f"{r['retrieval']['mrr']:.2f}",
    "chunk@1": lambda r: _pct(r["retrieval"]["chunk_top1"]),
    "chunk@5": lambda r: _pct(r["retrieval"]["chunk_top5"]),
    "Judge": lambda r: _judge(r["faithfulness"]),
    "Judge failed": lambda r: str(r["faithfulness"].get("failures_to_score", 0)),
    "Median": lambda r: f"{r['speed']['median_seconds']:.1f} s",
    "p90": lambda r: f"{r['speed']['p90_seconds']:.1f} s",
    "First token": lambda r: f"{r['speed']['median_first_token_seconds']:.1f} s",
    "Ingest": lambda r: f"{r['speed']['ingest_seconds']:.1f} s",
    "Load": lambda r: _load(r["run"]),
    "Download": lambda r: _gb(r["cost"].get("chat_model_bytes")),
    "Memory": lambda r: _gb(r["cost"].get("peak_loaded_bytes")),
    "Date": lambda r: r["run"]["date"],
    "Code": lambda r: r["run"]["code_version"],
    "Ollama": lambda r: r["run"]["ollama_version"],
}

SHORT_COLUMNS = (
    "Chat model",
    "Thinking",
    "Embedding",
    "Chunk",
    "Mode",
    "Correct",
    "Median",
)


def _markdown(results: Sequence[Row], columns: dict[str, Callable[[Row], str]]) -> str:
    """A Markdown table: header, separator, one row per result."""
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "---|" * len(columns),
    ]
    for result in results:
        lines.append(
            "| " + " | ".join(cell(result) for cell in columns.values()) + " |"
        )
    return "\n".join(lines)


def render_table(results: Sequence[Row]) -> str:
    """The full table, every column the issue (#290) lists."""
    return _markdown(results, COLUMNS)


def render_short_table(results: Sequence[Row]) -> str:
    """The README summary: what ran, how many were right, time and memory."""
    columns = {name: COLUMNS[name] for name in SHORT_COLUMNS}
    columns["Memory"] = COLUMNS["Memory"]
    return _markdown(results, columns)


def sort_results(results: Sequence[Row]) -> list[Row]:
    """Baseline first, then configurations by name; modes fast → high."""
    return sorted(
        results,
        key=lambda r: (
            r["config"]["name"] != "baseline",
            r["config"]["name"],
            ANSWER_MODES.index(r["mode"]),
        ),
    )


def render_block(results: Sequence[Row]) -> str:
    """The text between the markers: provenance line, then the table."""
    lead = (
        "Generated by `make experiments-table` from `docs/experiments/runs/`; "
        "do not edit by hand. Faithfulness judge in every row: "
        f"`{JUDGE_MODEL}`, thinking off. Load: 1-minute load average at the "
        "start and end of the timed answer phase; *not quiet* marks a row whose "
        "quiet gate ran out of time before the load fell under its threshold, "
        "so compare its times with care."
    )
    if not results:
        return f"{lead}\n\nNo experiment has been recorded yet."
    return f"{lead}\n\n{render_table(sort_results(results))}"


def replace_block(doc: str, block: str) -> str:
    """``doc`` with the text between :data:`START` and :data:`END` replaced.

    Raises:
        ValueError: Either marker is missing or they are out of order.
    """
    start, end = doc.find(START), doc.find(END)
    if start < 0 or end < start:
        raise ValueError(f"evaluation doc needs the {START} / {END} marker pair")
    return f"{doc[: start + len(START)]}\n{block}\n{doc[end:]}"


def load_results(runs_dir: Path) -> list[Row]:
    """Every result file in ``runs_dir``.

    Raises:
        ValueError: A file has a schema this generator does not know.
    """
    results = []
    for path in sorted(runs_dir.glob("*.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        if result.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(
                f"{path.name}: unknown schema {result.get('schema_version')}"
            )
        results.append(result)
    return results


def _generated(doc_path: Path, runs_dir: Path) -> tuple[str, str]:
    """``(current doc text, doc text with a freshly generated block)``."""
    current = doc_path.read_text(encoding="utf-8")
    return current, replace_block(current, render_block(load_results(runs_dir)))


def update_doc(doc_path: Path = EVALUATION_DOC, runs_dir: Path = RUNS_DIR) -> bool:
    """Rewrite the block; ``True`` when the file changed."""
    current, updated = _generated(doc_path, runs_dir)
    if updated == current:
        return False
    doc_path.write_text(updated, encoding="utf-8")
    return True


def doc_is_current(doc_path: Path = EVALUATION_DOC, runs_dir: Path = RUNS_DIR) -> bool:
    """Whether the committed block equals what the result files generate."""
    current, updated = _generated(doc_path, runs_dir)
    return current == updated


def main(argv: Sequence[str]) -> int:
    """CLI: rewrite the block, ``--check`` it, or print the ``--short`` table."""
    parser = argparse.ArgumentParser(prog="python -m tests.eval.experiment_table")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="exit 1 if stale")
    action.add_argument("--short", action="store_true", help="print README table")
    parser.add_argument("--doc", type=Path, default=EVALUATION_DOC)
    parser.add_argument("--runs", type=Path, default=RUNS_DIR)
    args = parser.parse_args(argv)
    if args.short:
        print(render_short_table(sort_results(load_results(args.runs))))
        return 0
    if args.check:
        current = doc_is_current(args.doc, args.runs)
        if not current:
            print("Experiments table is stale: run `make experiments-table`")
        return 0 if current else 1
    changed = update_doc(args.doc, args.runs)
    print("Experiments table updated" if changed else "Experiments table current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
