"""Retrieval metrics for the golden set, kept apart from answer faithfulness.

#168: a retrieval change (contextual retrieval #169, cross-encoder reranking
#170) must be attributable. The slow tier mixes retrieval, the answer model
and the judge, so a better or worse score there cannot say which one moved.
These metrics look at retrieval alone:

* **top-1** — the first file retrieved is an expected source;
* **top-5** — every expected source is among the first five *files*
  (a multi-document case needs both of its files there);
* **MRR** — mean reciprocal rank of the first expected file (0 if absent);
* **chunk@1** — the first *chunk* is answer-bearing: from an expected file
  and containing one of the case's keywords;
* **chunk@5** — every expected file has an answer-bearing chunk among the
  first five chunks, which is exactly the context the ``fast`` answer mode
  hands the model.

The first three rank files: chunks collapse to their file in first-seen
order, the same way citations do (#157), because people judge an answer by
the document it came from. The chunk columns exist because file rank can
hide a wrong chunk: a file's title chunk can rank first while the chunk that
holds the answer loses to a near-duplicate's. That is the failure contextual
retrieval (#169) targets, and chunk order is what reranking (#170) changes.

Citations (#234) are measured beside retrieval: for each case the ``fast``
mode's context is turned into citations by the app's own rule, given a
fixed reference answer that states the case's facts
(:func:`reference_answer`), and scored for recall (every expected file
cited) and precision (files cited that the case does not expect). That
isolates the citation rule from the answer model's wording.

This module is pure and stdlib-only so the ``diff`` command runs instantly
and needs neither Ollama nor Postgres. The measuring itself (ingest the
corpus with real embeddings, call ``RetrievalService``) lives in
``test_retrieval_metrics.py``. Usage, from ``backend/``::

    uv run python -m tests.eval.retrieval_metrics diff off.json on.json
"""

import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TOP_N = 5


@dataclass(frozen=True)
class CaseResult:
    """One golden case's retrieval outcome.

    Attributes:
        case_id: The golden case ``id``.
        category: The golden case ``category``.
        expected: Files the answer needs.
        chunks: Every retrieved chunk, best first, as ``(file_path,
            answer_bearing)``; answer-bearing means the chunk contains one of
            the case's keywords.
    """

    case_id: str
    category: str
    expected: tuple[str, ...]
    chunks: tuple[tuple[str, bool], ...]

    @property
    def ranking(self) -> tuple[str, ...]:
        """Distinct retrieved files, best first."""
        return tuple(dict.fromkeys(path for path, _ in self.chunks))

    @property
    def top1(self) -> bool:
        """The best-ranked file is one of the expected files."""
        return bool(self.ranking) and self.ranking[0] in self.expected

    @property
    def top5(self) -> bool:
        """Every expected file is within the first ``TOP_N`` files."""
        return set(self.expected) <= set(self.ranking[:TOP_N])

    @property
    def reciprocal_rank(self) -> float:
        """1 / rank of the first expected file; 0.0 when none was retrieved."""
        for rank, path in enumerate(self.ranking, start=1):
            if path in self.expected:
                return 1.0 / rank
        return 0.0

    def _answers(self, chunks: Sequence[tuple[str, bool]]) -> set[str]:
        """Expected files with an answer-bearing chunk among ``chunks``."""
        return {path for path, hit in chunks if hit and path in self.expected}

    @property
    def chunk_top1(self) -> bool:
        """The first chunk is answer-bearing and from an expected file."""
        return bool(self._answers(self.chunks[:1]))

    @property
    def chunk_top5(self) -> bool:
        """Every expected file has an answer-bearing chunk in the first five."""
        return self._answers(self.chunks[:TOP_N]) == set(self.expected)


def file_ranking(docs: Iterable[Any]) -> list[str]:
    """Collapse retrieved chunks (LangChain ``Document``) to files, first-seen order."""
    return list(dict.fromkeys(str(doc.metadata["file_path"]) for doc in docs))


def score_case(case: dict, docs: Sequence[Any]) -> CaseResult:
    """Score one golden case against retrieved chunks (LangChain ``Document``).

    A chunk is answer-bearing when it contains, case-insensitively, one of
    ``expected_all_keywords`` (multi-document cases: one fact per file) or
    else ``expected_any_keywords``.
    """
    keywords = case.get("expected_all_keywords") or case["expected_any_keywords"]
    lowered = [k.lower() for k in keywords]
    chunks = tuple(
        (
            str(doc.metadata["file_path"]),
            any(k in doc.page_content.lower() for k in lowered),
        )
        for doc in docs
    )
    return CaseResult(
        case_id=case["id"],
        category=case["category"],
        expected=tuple(case["expected_sources"]),
        chunks=chunks,
    )


def reference_answer(case: dict) -> str:
    """A fixed answer stating the case's facts, as a model would word them.

    Multi-document cases state one fact per file (``expected_all_keywords``);
    the rest their first ``expected_any_keywords`` entry.
    """
    facts = case.get("expected_all_keywords") or case["expected_any_keywords"][:1]
    return f"From your notes: {' and '.join(facts)}."


def citation_score(expected: Sequence[str], cited: Sequence[str]) -> tuple[int, int]:
    """``(expected files cited, cited files not expected)`` for one answer."""
    wanted = set(expected)
    return (
        sum(1 for path in wanted if path in cited),
        sum(1 for path in dict.fromkeys(cited) if path not in wanted),
    )


def summarise_citations(rows: Sequence[dict]) -> dict[str, dict[str, int]]:
    """Per-category citation counts, ``overall`` last.

    Each row holds ``category``, ``expected`` (files the case needs),
    ``hits`` and ``extras`` (from :func:`citation_score`). ``complete``
    counts answers that cite every expected file.
    """
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["category"], []).append(row)
    groups["overall"] = list(rows)
    return {
        name: {
            "n": len(group),
            "complete": sum(r["hits"] == r["expected"] for r in group),
            "hits": sum(r["hits"] for r in group),
            "expected": sum(r["expected"] for r in group),
            "extras": sum(r["extras"] for r in group),
        }
        for name, group in groups.items()
    }


def format_citation_table(summary: dict[str, dict[str, int]]) -> str:
    """Citation recall and extra files per category, as a fixed-width table."""
    lines = [
        f"{'category':<15} {'n':>3} {'all-cited':>10} {'recall':>8} {'extra-files':>12}"
    ]
    for name, row in summary.items():
        complete = f"{row['complete']}/{row['n']}"
        recall = f"{row['hits']}/{row['expected']}"
        lines.append(
            f"{name:<15} {row['n']:>3} {complete:>10} {recall:>8} {row['extras']:>12}"
        )
    return "\n".join(lines)


def _summarise(results: Sequence[CaseResult]) -> dict[str, float]:
    """Counts and rates for one group of results."""
    n = len(results)
    return {
        "n": n,
        "top1": sum(r.top1 for r in results) / n,
        "top5": sum(r.top5 for r in results) / n,
        "mrr": sum(r.reciprocal_rank for r in results) / n,
        "chunk_top1": sum(r.chunk_top1 for r in results) / n,
        "chunk_top5": sum(r.chunk_top5 for r in results) / n,
    }


def aggregate(results: Sequence[CaseResult]) -> dict[str, dict[str, float]]:
    """Per-category summaries in first-seen order, then ``overall`` last."""
    by_category: dict[str, list[CaseResult]] = {}
    for result in results:
        by_category.setdefault(result.category, []).append(result)
    summary = {name: _summarise(group) for name, group in by_category.items()}
    summary["overall"] = _summarise(results)
    return summary


def build_report(results: Sequence[CaseResult], meta: dict[str, Any]) -> dict:
    """The JSON-ready report: run settings, summary table, every case."""
    return {
        "meta": meta,
        "summary": aggregate(results),
        "cases": [
            {
                "id": r.case_id,
                "category": r.category,
                "expected": list(r.expected),
                "ranking": list(r.ranking),
                "top1": r.top1,
                "top5": r.top5,
                "rr": round(r.reciprocal_rank, 4),
                "chunk_top1": r.chunk_top1,
                "chunk_top5": r.chunk_top5,
            }
            for r in results
        ],
    }


# Table columns, in order; the JSON keys behind them are in _COLUMNS.
_HEADERS = ("top-1", "top-5", "MRR", "chunk@1", "chunk@5")
_COLUMNS = ("top1", "top5", "mrr", "chunk_top1", "chunk_top5")


def _pct(rate: float) -> str:
    return f"{rate * 100:.0f}%"


def format_table(report: dict) -> str:
    """One small fixed-width table: a row per category, ``overall`` last."""
    lines = [f"{'category':<15} {'n':>3}{''.join(f'{h:>8}' for h in _HEADERS)}"]
    for name, row in report["summary"].items():
        cells = [
            _pct(row["top1"]),
            _pct(row["top5"]),
            f"{row['mrr']:.2f}",
            _pct(row["chunk_top1"]),
            _pct(row["chunk_top5"]),
        ]
        lines.append(f"{name:<15} {row['n']:>3}{''.join(f'{c:>8}' for c in cells)}")
    return "\n".join(lines)


def _delta(before: float, after: float) -> str:
    return f"{(after - before) * 100:+.0f}"


def _flips(before: dict, after: dict) -> list[str]:
    """Cases whose top-1 or top-5 outcome changed between two reports."""
    old = {case["id"]: case for case in before["cases"]}
    lines = []
    for case in after["cases"]:
        prior = old.get(case["id"])
        if prior is None:
            continue
        for key, label in (
            ("top1", "top-1"),
            ("top5", "top-5"),
            ("chunk_top1", "chunk@1"),
            ("chunk_top5", "chunk@5"),
        ):
            if prior[key] != case[key]:
                change = "miss -> hit" if case[key] else "hit -> miss"
                lines.append(f"{case['id']}: {label} {change}")
    return lines


def diff_reports(before: dict, after: dict) -> str:
    """Per-category change (after minus before) and the cases that flipped.

    Rates change in percentage points; MRR changes as a plain difference.
    """
    lines = [f"{'category':<15} {'n':>3}{''.join(f'{h:>8}' for h in _HEADERS)}"]
    for name, row in after["summary"].items():
        prior = before["summary"].get(name)
        if prior is None:
            lines.append(f"{name:<15} {row['n']:>3}  (new category)")
            continue
        cells = [
            f"{row[key] - prior[key]:+.2f}"
            if key == "mrr"
            else _delta(prior[key], row[key])
            for key in _COLUMNS
        ]
        lines.append(f"{name:<15} {row['n']:>3}{''.join(f'{c:>8}' for c in cells)}")
    flips = _flips(before, after)
    lines.append("")
    lines.extend(flips or ["no case changed"])
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    """CLI: ``diff BEFORE.json AFTER.json`` prints the change. Returns exit code."""
    if len(argv) != 3 or argv[0] != "diff":
        print(
            "usage: python -m tests.eval.retrieval_metrics diff BEFORE AFTER",
            file=sys.stderr,
        )
        return 2
    before, after = (json.loads(Path(p).read_text(encoding="utf-8")) for p in argv[1:])
    print(format_table(after))
    print("\nchange, after minus before (points):")
    print(diff_reports(before, after))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
