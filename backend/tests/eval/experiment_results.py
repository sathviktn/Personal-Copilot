"""Turn one experiment run into its committed result file (#290).

The live run (``test_experiment_run.py``) collects raw facts: each answer
with its citations and timings, the judge's verdicts, the retrieval report,
the ingest time, and what Ollama says about versions, sizes and memory. This
module turns those into the result dict written to
``docs/experiments/runs/<config>-<mode>.json``, which the table generator
(``experiment_table.py``) reads. It is pure so the fast tests can feed it
fakes; nothing here talks to Ollama or Postgres.

Load-bearing decisions:

* **The deterministic checks are the score.** ``answers.correct`` counts the
  cases :func:`tests.eval.answer_checks.case_failures` passes, the same rules
  as the published live-API numbers. The judge's numbers sit beside them.
* **The judge is held constant** (:data:`JUDGE_MODEL`, thinking off) across
  every row, whatever chat model answered, and a verdict the judge could not
  produce is counted as a failure to score, never as a zero.
* **Stable field names** (:data:`SCHEMA_VERSION`). A renamed or removed
  field is a new schema version, so old result files stay readable.
* **Only failed answers keep their text**: enough to explain a miss without
  committing 42 answers per row.
"""

import json
import statistics
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.eval.answer_checks import FAITHFULNESS_THRESHOLD, case_failures
from tests.eval.experiment_config import ExperimentConfig

#: Bump when a field of the result file is renamed or removed.
SCHEMA_VERSION = 1

#: The faithfulness judge for every row (thinking off; ``ollama_judge.py``).
JUDGE_MODEL = "qwen3:14b"


@dataclass(frozen=True)
class AnswerRecord:
    """One golden question as the chat answered it.

    Attributes:
        case_id: The golden case ``id``.
        category: The golden case ``category``.
        kind: ``grounded``, ``refusal`` or ``injection``.
        answer: The final answer text (the ``done`` event's ``answer``).
        cited: ``file_path`` of every citation, in the order returned.
        total_seconds: Request sent until the ``done`` event arrived.
        first_token_seconds: Request sent until the first ``token`` event,
            or until ``done`` when none came (a refusal arrives whole).
        failures: Failed deterministic checks; empty means correct.
    """

    case_id: str
    category: str
    kind: str
    answer: str
    cited: tuple[str, ...]
    total_seconds: float
    first_token_seconds: float
    failures: tuple[str, ...]

    @property
    def passed(self) -> bool:
        """Every deterministic check passed."""
        return not self.failures


@dataclass(frozen=True)
class JudgeVerdict:
    """The faithfulness judge on one grounded answer.

    Attributes:
        case_id: The golden case ``id``.
        score: 0..1, or ``None`` when the judge failed to produce one.
        error: Why the judge failed (exception type and message), if it did.
    """

    case_id: str
    score: float | None
    error: str | None = None


def record_answer(
    case: dict,
    answer: str,
    cited: Sequence[str],
    total_seconds: float,
    first_token_seconds: float,
) -> AnswerRecord:
    """Score one streamed answer with the shared deterministic checks."""
    return AnswerRecord(
        case_id=case["id"],
        category=case["category"],
        kind=case["kind"],
        answer=answer.strip(),
        cited=tuple(cited),
        total_seconds=total_seconds,
        first_token_seconds=first_token_seconds,
        failures=tuple(case_failures(case, answer, list(cited))),
    )


def _count(records: Sequence[AnswerRecord], kind: str) -> tuple[int, int]:
    """``(passed, total)`` among records of one kind."""
    group = [r for r in records if r.kind == kind]
    return sum(r.passed for r in group), len(group)


def answer_summary(records: Sequence[AnswerRecord]) -> dict[str, Any]:
    """Correct answers overall and per kind, and the failed case ids in order."""
    grounded, grounded_total = _count(records, "grounded")
    refusals, refusals_total = _count(records, "refusal")
    injection, injection_total = _count(records, "injection")
    return {
        "correct": sum(r.passed for r in records),
        "total": len(records),
        "grounded_correct": grounded,
        "grounded_total": grounded_total,
        "refusals_correct": refusals,
        "refusals_total": refusals_total,
        "injection_correct": injection,
        "injection_total": injection_total,
        "failed_cases": [r.case_id for r in records if not r.passed],
    }


def percentile(values: Iterable[float], fraction: float) -> float:
    """The ``fraction`` quantile with linear interpolation between ranks.

    The same rule as NumPy's default, so p90 of 42 answers lies between the
    37th and 38th fastest rather than jumping to one of them.

    Raises:
        ValueError: ``values`` is empty.
    """
    ordered = sorted(values)
    if not ordered:
        raise ValueError("percentile of no values")
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def timing_summary(records: Sequence[AnswerRecord]) -> dict[str, float]:
    """Median and p90 answer time and median time to first token, in seconds."""
    totals = [r.total_seconds for r in records]
    return {
        "median_seconds": round(statistics.median(totals), 1),
        "p90_seconds": round(percentile(totals, 0.9), 1),
        "median_first_token_seconds": round(
            statistics.median(r.first_token_seconds for r in records), 1
        ),
    }


def judge_summary(verdicts: Sequence[JudgeVerdict] | None) -> dict[str, Any]:
    """Mean faithfulness, passes and failures to score; ``None`` = judge skipped."""
    scores = [v.score for v in verdicts or [] if v.score is not None]
    return {
        "model": JUDGE_MODEL,
        "thinking": False,
        "threshold": FAITHFULNESS_THRESHOLD,
        "skipped": verdicts is None,
        "scored": len(scores),
        "passed": sum(score >= FAITHFULNESS_THRESHOLD for score in scores),
        "mean": round(statistics.fmean(scores), 2) if scores else None,
        "failures_to_score": sum(v.score is None for v in verdicts or []),
    }


def retrieval_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """The overall row of a ``retrieval_metrics`` report, plus the misses."""
    overall = report["summary"]["overall"]
    return {
        "cases": overall["n"],
        **{
            key: round(overall[key], 4)
            for key in ("top1", "top5", "mrr", "chunk_top1", "chunk_top5")
        },
        "top1_misses": [c["id"] for c in report["cases"] if not c["top1"]],
        "chunk_top1_misses": [c["id"] for c in report["cases"] if not c["chunk_top1"]],
    }


def parse_sse(lines: Iterable[str]) -> Iterator[tuple[str, dict]]:
    """Yield ``(event, data)`` from Server-Sent Event lines.

    The app sends one ``event:`` line and one JSON ``data:`` line per event,
    ended by a blank line (``answer_stream.StreamEvent.to_sse``). Comment
    lines (``:``) are skipped; an event without its blank line is dropped.
    """
    event, data = "", ""
    for line in lines:
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data = line.removeprefix("data:").strip()
        elif line == "" and event:
            yield event, json.loads(data or "{}")
            event, data = "", ""


def _tag_names(model: str) -> set[str]:
    """Spellings Ollama may list a model under (``:latest`` is implicit)."""
    return {model, f"{model}:latest"} if ":" not in model else {model}


def model_bytes(tags: Mapping[str, Any], model: str) -> int | None:
    """Download size of ``model`` from Ollama's ``/api/tags``; ``None`` if absent."""
    names = _tag_names(model)
    for entry in tags.get("models", []):
        if entry.get("name") in names or entry.get("model") in names:
            return int(entry["size"])
    return None


def loaded_bytes(ps: Mapping[str, Any]) -> int:
    """Memory of every model loaded right now, from Ollama's ``/api/ps``."""
    return sum(int(entry.get("size", 0)) for entry in ps.get("models", []))


def _case_rows(
    records: Sequence[AnswerRecord], verdicts: Mapping[str, JudgeVerdict]
) -> list[dict[str, Any]]:
    """One row per case; only a failed answer keeps its text."""
    rows = []
    for record in records:
        verdict = verdicts.get(record.case_id)
        row: dict[str, Any] = {
            "id": record.case_id,
            "category": record.category,
            "kind": record.kind,
            "passed": record.passed,
            "failures": list(record.failures),
            "cited": list(record.cited),
            "total_seconds": round(record.total_seconds, 2),
            "first_token_seconds": round(record.first_token_seconds, 2),
            "faithfulness": verdict.score if verdict else None,
            "judge_error": verdict.error if verdict else None,
        }
        if not record.passed:
            row["answer"] = record.answer
        rows.append(row)
    return rows


def build_result(
    *,
    config: ExperimentConfig,
    mode: str,
    records: Sequence[AnswerRecord],
    judge: dict[str, Any],
    verdicts: Mapping[str, JudgeVerdict],
    retrieval: dict[str, Any],
    ingest_seconds: float,
    runtime: Mapping[str, Any],
) -> dict[str, Any]:
    """The JSON-ready result of one configuration in one mode.

    Args:
        config: The configuration that ran.
        mode: The answer mode of this row.
        records: Every golden question's answer, in golden-set order.
        judge: :func:`judge_summary` of this mode's verdicts.
        verdicts: Verdict per case id (grounded cases the judge saw).
        retrieval: :func:`retrieval_summary` of the configuration's index.
        ingest_seconds: Wall clock to index the golden corpus.
        runtime: ``date``, ``code_version``, ``ollama_version``, machine
            facts, ``load_average`` of the answer phase, the ``quiet_gate``
            report (#291), and the byte counts ``chat_model_bytes``,
            ``embedding_model_bytes`` and ``peak_loaded_bytes``.
    """
    cost_keys = ("chat_model_bytes", "embedding_model_bytes", "peak_loaded_bytes")
    return {
        "schema_version": SCHEMA_VERSION,
        "config": config.model_dump(exclude={"modes"}),
        "mode": mode,
        "run": {k: v for k, v in runtime.items() if k not in cost_keys},
        "answers": answer_summary(records),
        "retrieval": retrieval,
        "faithfulness": judge,
        "speed": {**timing_summary(records), "ingest_seconds": ingest_seconds},
        "cost": {key: runtime.get(key) for key in cost_keys},
        "cases": _case_rows(records, verdicts),
    }


def result_file(directory: Path, config_name: str, mode: str) -> Path:
    """Where one configuration's row for one mode is written."""
    return directory / f"{config_name}-{mode}.json"
