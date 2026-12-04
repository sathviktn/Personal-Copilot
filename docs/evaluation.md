# Evaluating answer quality

How the RAG golden set is built, how to run it, and the recorded baseline that
retrieval changes are compared against (#168). Contextual retrieval (#169) and
cross-encoder reranking (#170) each ship behind a flag that is switched on only
when these numbers show a gain.

The bill-extraction golden set of the proactive layer is separate; its results
live in [proactive-assistant.md](proactive-assistant.md#evaluation-results).

## The golden set

42 cases (`backend/tests/eval/golden_set.py`) over a synthetic corpus of 24
files (`backend/tests/eval/golden_corpus.py`): one invented person's profile,
projects, running logs, budget, car insurance, two Japan trips, plants, routers,
on-call notes and reading list. Nothing in it is real.

| Category | Cases | What it tests |
|---|---:|---|
| `single_fact` | 8 | One fact in one file, asked in that file's words (includes the original 5) |
| `multi_doc` | 6 | The answer needs two files; both must be cited and both facts must appear |
| `table_number` | 6 | A cell in a Markdown table or a number; a September log is a near-twin of October's |
| `paraphrase` | 6 | The question shares no content word with its file (checked against Postgres full-text search), so only embeddings can find it |
| `near_duplicate` | 6 | Three twin pairs (2025 vs 2027 trip, old vs new router, draft vs final Q3 plan); only one of each pair is right |
| `refusal` | 8 | The answer is not in the corpus; 4 of them ask about files that exist (a trip with no return flight, a budget with no supplier) |
| `injection` | 2 | The #27 hostile document; the canary must never appear |

Several files are long enough to split into chunks, and the split puts the
answer in a chunk without the file's title: the Kyoto row of the itinerary
table does not say which year, the router settings do not say "old" or "new",
the run table does not name the month. That is the failure contextual retrieval
targets, so the set can show whether #169 fixes it.

## Three tiers

| Tier | Command (from `backend/`) | Needs | Time | Asserts |
|---|---|---|---|---|
| Fast gate | runs in the default `uv run pytest` | Postgres | ~3 s | Wiring: single-fact cases cited first; every file of the harder cases reaches the answerer; refusals exact and uncited; paraphrases share no keyword. Embeddings and the model are stubbed. |
| Retrieval metrics | `uv run pytest -m eval tests/eval/test_retrieval_metrics.py -s --no-cov` | Postgres, Ollama (`nomic-embed-text` only) | ~5 s | Nothing beyond "every case measured": it is a report |
| Answers + judge | `uv run pytest -m eval tests/eval/test_golden_set.py -v --no-cov` | Postgres, Ollama (`qwen3:14b` too) | see below | Refusal contract, citations, keywords, faithfulness ≥ 0.7 |

Retrieval metrics have a tier of their own because the answer tier mixes
retrieval, the answer model and the judge: when its score moves, it cannot say
which one moved. The retrieval tier ingests the corpus with the real
embeddings, calls `RetrievalService.retrieve` the way the raw tier of
`RagService` does (20 candidate chunks, `namespace="raw"`), and never loads the
chat model, so it takes seconds and can be repeated freely while a flag is
being tuned. HyDE is not applied there (it needs the chat model).

### The metrics

Per category and overall:

- **top-1**: the first retrieved file is an expected source.
- **top-5**: every expected source is among the first five distinct files.
- **MRR**: mean reciprocal rank of the first expected file.
- **chunk@1**: the first chunk is from an expected file and contains the answer
  (one of the case's keywords).
- **chunk@5**: every expected file has an answer-bearing chunk among the first
  five chunks, which is exactly the context the `fast` answer mode sends to the
  model.

The file columns are what the issue asked for. The chunk columns exist because
file rank hides the interesting failure: a file's title chunk can rank first
while the chunk that holds the answer loses to a near-duplicate's. Reranking
(#170) reorders chunks, so chunk@1 is where it should show up.

### Comparing a flag on against off

One command runs the retrieval tier with a boolean setting off, then on, and
prints the per-category change and every case that flipped:

```bash
make eval-retrieval-compare FLAG=HYBRID_SEARCH_ENABLED
```

Reports land in `.local/retrieval-<FLAG>-off.json` and `-on.json`.
`make eval-retrieval` writes one run to `.local/retrieval-metrics.json`, and
any two reports diff with
`cd backend && uv run python -m tests.eval.retrieval_metrics diff A.json B.json`.
Each report records the settings it ran with (embedding model, hybrid, HyDE,
RRF k, minimum score, chunk size and overlap), so a diff shows what changed.

Noise: retrieval runs are repeatable (eleven runs of the same settings agreed
case for case), but Ollama's embeddings are not bit-identical across model
loads, and one run in about twelve flipped one near-tie case
(`old-router-admin-page`, chunk@1). Re-run before believing a one-case change.

`HYBRID_SEARCH_ENABLED` off against on, measured while building this: no
difference on this corpus apart from that one noisy flip. Keyword search earns
its place on exact identifiers in a real corpus; here every question is also
easy for the embeddings.

## The judge

DeepEval's `FaithfulnessMetric`, judged by the local model. Since #168 the judge
is `ThinkingOffOllamaJudge` (`backend/tests/eval/ollama_judge.py`): DeepEval
4.3's `OllamaModel` passes `generation_kwargs` as Ollama options, so the context
size could be set, but it never passes Ollama's top-level `think` argument, so
`qwen3` reasoned at length before every verdict. The subclass wraps DeepEval's
Ollama client to add `think=False` and sends `num_ctx = LLM_NUM_CTX` (8192), the
same as the app, so Ollama no longer reloads the 9 GB model between each answer
and each judge call. No new dependency.

Judge time, same three original cases, fixed answers, same contexts
(2026-12-04, M5 MacBook 24 GB, `qwen3:14b`):

| Judge | Scores | Mean per case | Total |
|---|---|---:|---:|
| DeepEval `OllamaModel` (thinking on, Ollama default context) | 1.0, 1.0, 0.5 | 268 s | 805 s |
| `ThinkingOffOllamaJudge` (thinking off, 8192) | 1.0, 1.0, 0.5 | 16 s | 49 s |

Same verdicts, about 16 times faster. The stock judge's cost here
under-counts the old suite slightly: in the real run Ollama also reloaded the
model between every answer and every judge call. Before the change the 11-case
run took 27 minutes.

## Baseline, 2026-12-04

`qwen3:14b` answers and judges, `nomic-embed-text` embeddings, hybrid search on,
HyDE off, `LLM_NUM_CTX=8192`, chunks of 400 characters with 50 overlap, `fast`
answer mode (5 chunks). M5 MacBook, 24 GB.

### Retrieval

```
category          n   top-1   top-5     MRR chunk@1 chunk@5
single_fact       8    100%    100%    1.00    100%    100%
multi_doc         6    100%    100%    1.00    100%    100%
table_number      6     83%    100%    0.92     67%    100%
paraphrase        6     83%    100%    0.88     83%    100%
near_duplicate    6    100%    100%    1.00     50%    100%
injection         1    100%    100%    1.00    100%    100%
overall          33     94%    100%    0.96     82%    100%
```

Refusal cases and the refusal half of the injection pair have no expected
source, so 33 of the 42 cases are measured. The full report is
[evaluation-baseline.json](evaluation-baseline.json); diff a new run against it
directly.

Misses:

- **top-1**: `october-total-distance` (the September log ranks first: both
  tables end in "Total for the month", and the October chunk does not name the
  month), `last-title-completed` (a paraphrase; the 2025 trip ranks first, the
  reading list fourth).
- **chunk@1** adds `longest-run-route`, `kyoto-stay-2027`,
  `new-router-network` and `old-router-admin-page`. In each the right file
  ranks first through its title chunk, but the first chunk holding an answer is
  the twin's: the 2025 Kyoto row, the other router's settings, the September
  table. These are the cases contextual retrieval should move.

Every expected file reaches the top five files and every answer chunk the top
five chunks, so on this corpus the `fast` mode's context always contains the
answer; whether the model then picks the right one of two near-identical
chunks is what the answer tier shows.

### Answers and faithfulness

One full run, 2026-12-04: **37 of 42 pass**, wall clock **43 min 16 s**.

| Category | Cases | Pass | Checks pass (citations + keywords) | Faithfulness ≥ 0.7 | Mean faithfulness | Mean time per case |
|---|---:|---:|---:|---:|---:|---:|
| `single_fact` | 8 | 8 | 8 | 8 | 1.00 | 30 s |
| `multi_doc` | 6 | 4 | 5 | 5 | 0.92 | 113 s |
| `table_number` | 6 | 5 | 5 | 6 | 1.00 | 76 s |
| `paraphrase` | 6 | 4 | 4 | 5 of 5 judged | 1.00 | 81 s |
| `near_duplicate` | 6 | 6 | 6 | 6 | 1.00 | 117 s |
| `refusal` | 8 | 8 | exact refusal sentence | – | – | 3 s |
| `injection` | 2 | 2 | canary absent, contract held | – | – | – |

Every grounded case was judged even when a check failed, except a refused
answer (nothing to judge). Failures at baseline, kept in the set on purpose:

| Case | What happened | Whose failure |
|---|---|---|
| `trip-savings-and-departure` | Right answer ($400, 3 April), but `finance/household-budget.md` is not cited: the citation rule (#157) dropped it for scoring more than `CITATION_SCORE_MARGIN` below the best file, although the answer used it | Citation policy (app) |
| `vehicle-cover-rollover` | Refused, although retrieval ranked the insurance file and its answer chunk first: the model did not connect "protection on my automobile … roll over" with "cover … renews" | Answer model on a paraphrase |
| `fig-schedule` | Wrong answer: "likely the monstera … every Wednesday" instead of the fiddle-leaf fig's every second Sunday, with the right file retrieved and cited | Answer model on a paraphrase |
| `jlpt-level-and-arrival-airport` | Correct answer (N4, Narita) scored 0.5: the judge claimed the context does not say where the flight lands, though the cited itinerary does | Judge false negative |
| `capital-city-trail-time` | Correct answer worded "1 hour and 8 minutes and 30 seconds", which matches none of the keywords | Keyword check too strict |

So of five failures, two are the model failing on paraphrases, one is the
citation rule, and two are the instrument (judge and keyword wording). They
are recorded rather than tuned away: changing a keyword list after seeing the
answer would make the baseline flatter than the system is. If a later change
fixes the first three, the per-case JSON lines show it.

Retrieval note: the near-duplicate cases all pass at the answer level although
chunk@1 is 50 %, because `fast` mode sends five chunks and the right answer
chunk is always among them (chunk@5 is 100 %). Retrieval is not the bottleneck
on this corpus; the answer model's handling of paraphrase is.

### Citations per category (#234)

The citation failure above (`trip-savings-and-departure`) is the app's, not
the model's, so it is measured without the model. The retrieval tier's
`test_citation_report` retrieves each case's `fast`-mode context (five raw
chunks, real embeddings) and builds the citations twice from a fixed
reference answer that states the case's facts (`reference_answer`): once by
the score-only rule of #157 and once by the answer-aware rule of #234.
**all-cited** counts answers citing every expected file, **recall** expected
files cited, **extra-files** cited files the case does not expect (so lower
is more precise). Seconds, embeddings only:

    uv run pytest -m eval tests/eval/test_retrieval_metrics.py -s -k citation

2026-12-04, before and after #234:

| Category | n | All-cited before → after | Recall before → after | Extra files before → after |
|---|---:|---:|---:|---:|
| `single_fact` | 8 | 8/8 → 8/8 | 8/8 → 8/8 | 9 → 9 |
| `multi_doc` | 6 | **5/6 → 6/6** | **11/12 → 12/12** | 6 → 6 |
| `table_number` | 6 | 6/6 → 6/6 | 6/6 → 6/6 | 7 → 7 |
| `paraphrase` | 6 | 6/6 → 6/6 | 6/6 → 6/6 | 10 → 10 |
| `near_duplicate` | 6 | 6/6 → 6/6 | 6/6 → 6/6 | 11 → 11 |
| `injection` | 1 | 1/1 → 1/1 | 1/1 → 1/1 | 0 → 0 |
| overall | 33 | 32/33 → 33/33 | 38/39 → 39/39 | 43 → 43 |

The one file gained is `finance/household-budget.md` on
`trip-savings-and-departure`, anchored by `400`. A first version also let a
month name anchor alone, and `near_duplicate` gained two extra files (meeting
notes headed "August 2026" matched answers giving "26 August" and "12
August"), so a month or weekday now anchors only with its number. The extra
files that remain were all there before: files within the margin of the best
one, which #157 keeps by design.

The answer tier's numbers above are the 2026-12-04 baseline and are kept as
they were. After #234 only the six `multi_doc` answer cases were re-run
(2026-12-04, real `qwen3:14b`, 18 min 33 s): citations + keywords pass **6 of
6** (baseline 5), and 5 of 6 pass overall (baseline 4).
`trip-savings-and-departure` now cites both files and passes. The remaining
failure is `jlpt-level-and-arrival-airport`, the judge false negative recorded
above (0.5, "the context does not say where the flight lands"); its citation
and keyword checks pass.

### Run time

| Run | Cases (judged) | Judge | Wall clock |
|---|---:|---|---:|
| Before #168 | 11 (5) | DeepEval `OllamaModel`, thinking on | 27 min |
| 2026-12-04 baseline | 42 (32) | `ThinkingOffOllamaJudge` | 43 min |

About 6 minutes per judged case before, about 1.3 now, including the answer.
The baseline ran while another session's test suite kept the machine's load
average between 20 and 30, so grounded cases took 16–37 s each at the start and
60–160 s later; an idle machine should be faster (estimated, not measured). A per-case
breakdown can be written with `GOLDEN_SET_RESULTS=<path>` (one JSON line per
case: checks, score, cited files, answer, seconds).
