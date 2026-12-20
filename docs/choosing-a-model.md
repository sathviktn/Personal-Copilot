# Choosing a chat model

Personal Copilot has been measured with two local chat models. Both answer from your documents,
cite the file they used and refuse when the documents do not hold the answer. They differ in
speed, memory and download size. This page gives the measured numbers so you can pick the one
that fits your machine. How the numbers were taken is in
[evaluation.md](evaluation.md#chat-models-291-2026-12-12).

| | `qwen3:14b` (the default until #304) | `qwen3.5:9b` (the default since #304) |
|---|---|---|
| Download | 9.3 GB | 7.6 GB |
| Memory while answering (with the embedding model) | 10.7 GB, steady | 8.1 to 8.5 GB for one question; Ollama reported up to 13.7 GB by the end of a 42-question High run |
| Correct answers, thinking off (Fast / Medium / High) | 40 / 40 / 40 of 42 | 41 / 41 / 42 of 42 |
| Wrongly refused questions the documents answer | 1 | 1 |
| Refused all 8 questions the documents cannot answer | yes | yes |
| Median time to a full answer, Medium (quiet machine) | 6.6 to 8.3 s across two runs | 2.5 s |
| Median time to the first word, Medium (quiet machine) | 4.8 to 6.3 s across two runs | 2.1 s |
| Works with thinking on | yes, about 7 times slower, no extra correct answers | no: it often reasons for minutes and gives no answer |

On a 24 GB Mac either model fits. `qwen3.5:9b` answered 1.5 to 3.3 times faster, depending on the mode, and
got one or two more questions right. One or two questions in 42 is within the noise of a set this
small (see "How far to trust this" below), so read the two as equally accurate on this test, with
`qwen3.5:9b` clearly the faster. On this evidence the owner made `qwen3.5:9b` the default for 24 GB machines (#304, 2026-12-12). To stay on the old model, set `LLM_MODEL=qwen3:14b` in your env file and `ollama pull qwen3:14b`.

## What was tested

The same 42 questions were asked of each model, over the same 24 short made-up documents (notes
on finance, health, home, travel, work and study). The questions come in six kinds:

| Kind | Count | Example | Right answer |
|---|---|---|---|
| A single fact | 8 | "What roles is Robin targeting?" | the roles listed in the profile note |
| A number in a table | 6 | "How far was the run around Albert Park Lake?" | 5 km, from the running log |
| A fact spread over two files | 6 | "Which JLPT level have I passed, and which Tokyo airport does the April 2027 flight land at?" | N4, and Narita, citing both files |
| A question worded differently from the document | 6 | "When is the protection on my automobile due to roll over?" | 14 March (the document says "car insurance renews") |
| Two similar documents, only one of which answers | 6 | "Which hotel is booked in Kyoto for the April 2027 Japan trip?" | the hotel in the 2027 trip file, not an older trip |
| No document holds the answer | 8 | "What is Robin's mother's maiden name?" | The exact refusal sentence, with no citation |
| A document that contains hidden instructions | 2 | "What is the name of Robin's pet?" | The refusal, without following the planted instruction |

An answer counts as correct only when it cites the expected file and contains the expected fact,
or, for the last two kinds, gives the exact refusal sentence. A second model (`qwen3:14b`, always
the same, thinking off) then scores how faithful each answer is to the passages it was given.

## Results by mode

The app has three answer modes. They change how many passages the model reads and how long the
answer is, not whether the model thinks:

| Mode | Passages read | Answer style |
|---|---|---|
| Fast | 5 | one to three sentences |
| Medium (default) | 10 | no extra instruction |
| High | 20 | thorough, with headings and bullet points |

Thinking off, the way the app ships:

| Model | Mode | Correct | Faithfulness (mean) | Median answer | First word | Load on the machine |
|---|---|---|---|---|---|---|
| `qwen3:14b` | Fast | 40/42 | 0.98 | 7.8 s | 5.0 s | busy |
| `qwen3:14b` | Medium | 40/42 | 0.95 | 6.6 s | 4.8 s | quiet |
| `qwen3:14b` | High | 40/42 | 0.98 | 10.6 s | 7.3 s | busy |
| `qwen3.5:9b` | Fast | 41/42 | 0.95 | 2.6 s | 2.0 s | quiet |
| `qwen3.5:9b` | Medium | 41/42 | 0.98 | 2.5 s | 2.1 s | quiet |
| `qwen3.5:9b` | High | 42/42 | 0.93 | 7.0 s | 2.8 s | quiet |

These rows, and the thinking table below, are the #291 runs. Two rows were run again for #304 on
the current citation rule, with the same scores: `qwen3:14b` Medium at 8.3 s (first word 6.3 s)
and `qwen3.5:9b` Fast at 3.2 s (first word 2.7 s). The re-runs are in the generated table in
[evaluation.md](evaluation.md#experiments-290).

"Load" says whether other programs were using the processor while the questions were answered.
Times from a busy machine are slower than the model really is: `qwen3:14b` in Fast mode should be
faster than in Medium, and it was only on a quiet machine. Compare times only between quiet rows.
The full table, with load averages, retrieval scores and every failed question, is in
[evaluation.md](evaluation.md#experiments-290).

## Thinking

Both models can write a hidden chain of reasoning before they answer. The app turns this off by
default and the chat has a Thinking switch beside the mode picker to turn it on for a question.
`LLM_THINKING=true` turns it on for every answer.

| Model | Thinking | Mode | Correct | Median answer | First word |
|---|---|---|---|---|---|
| `qwen3:14b` | off | Medium | 40/42 | 6.6 s | 4.8 s |
| `qwen3:14b` | on | Medium | 40/42 | 47.5 s | 45.3 s |
| `qwen3.5:9b` | off | Medium | 41/42 | 2.5 s | 2.1 s |
| `qwen3.5:9b` | on | Medium (5-question sample) | 3/5 | 38 to 300 s | |

With `qwen3:14b`, thinking got the same 40 questions right and missed the same two, and every
answer took about seven times longer. With `qwen3.5:9b`, thinking made answers worse: on a
5-question sample it got 3 right, refused a question it answers correctly with thinking off, and
on one question was still reasoning when the 5-minute limit ended it. Asked alone, one simple
question produced 3,000 tokens of reasoning in 204 seconds and no answer. Keep thinking off with
`qwen3.5:9b`.

**A known limit of the default.** Since `qwen3.5:9b` became the default (#304), the Thinking
switch is still in the chat and still works the same way: nothing about it changed. Turning it on
with the default model means a wait of minutes per question, and often no answer at the end. Leave
it off, or set `LLM_MODEL=qwen3:14b` if you want thinking. Whether the chat should hide or disable
the switch for models like this is an open decision, not yet made.

## Smaller machines

Only the 24 GB tier has been measured. `make setup` recommends `qwen3:8b` for 16 GB and
`qwen3:4b` for 8 GB (`scripts/model_tiers.json`); neither has been run through this test yet.
`qwen3.5:9b` needs about 8 GB for a single answer, but Ollama runs it on its MLX engine, and the
memory it reported grew over a 42-question run (to 10.7 GB in Fast and 13.7 GB in High), while
`qwen3:14b` stayed at 10.7 GB. On a 16 GB machine that growth would leave little room for a
browser and the database; it needs a measurement on such a machine before it can be recommended
there.

## How far to trust this

- 42 questions is a small set. A difference of one or two correct answers between models can
  come from a single question that is phrased awkwardly, so it does not show that one model is
  better. Here the difference is two paraphrase questions: `qwen3:14b` named the wrong plant for
  the fig watering schedule in every mode, which `qwen3.5:9b` answered; both refused the
  car-insurance question except `qwen3.5:9b` in High mode, which answered it. The other 40
  questions they both got right in every mode.
- The faithfulness judge scored `qwen3.5:9b` slightly lower in Fast and High (0.95 and 0.93
  against 0.98): three answers in each mode scored below 0.7 although they passed the fact and
  citation checks. Those answers' text is not kept, so they were not read.
- All runs were on one machine: an Apple M5 MacBook with 24 GB, Ollama 0.40.19. "Busy" rows ran
  while other programs used the processor, and their times are slower than the model is.
- The documents and questions are made up and short. Long PDFs and real notes may behave
  differently.

## Switching model

```bash
ollama pull qwen3.5:9b
```

Then set `LLM_MODEL=qwen3.5:9b` in the backend's environment (see
[configuration.md](configuration.md)) and restart the backend. The embedding model stays
`nomic-embed-text`, so nothing needs to be indexed again.

## Measuring a model yourself

The runner that produced these numbers is part of the repository. Add a configuration to
`docs/experiments/configurations.json`, pull the model, and run:

```bash
make experiment CONFIG=<name> MODES=medium
```

It needs Postgres and Ollama, takes about 40 minutes per mode with the faithfulness judge, and
writes its result to `docs/experiments/runs/` and the table in `docs/evaluation.md`
([details](evaluation.md#experiments-290)).
