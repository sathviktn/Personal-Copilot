<div align="center">

# Personal Copilot

**Ask your own documents a question. Get an answer with its source, or an honest "that's not in your documents". It runs on your own computer.**

[![Version](https://img.shields.io/badge/version-1.0.1-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Backend tests](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml/badge.svg?branch=develop&event=pull_request)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml)
[![Frontend tests](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml/badge.svg?branch=develop&event=pull_request)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml)
[![Security scan](https://github.com/sathviktn/personal-copilot/actions/workflows/security.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/security.yml)
![Platform: Apple Silicon Mac](https://img.shields.io/badge/platform-Apple%20Silicon%20Mac-555)
![Runs locally](https://img.shields.io/badge/runs-locally-2ea44f)
![Built with Python and React](https://img.shields.io/badge/built%20with-Python%20%C2%B7%20React-3776AB)

<img src="docs/media/hero.gif" width="720" alt="A question, 'How much is my car insurance premium?', is typed into the chat. The answer, 'The annual car insurance premium is $912.', appears with one source, finance/car-insurance.md, which is then opened to show the passage it came from.">

*Ask a question, get the answer and the file it came from, then open that file to check.*

</div>

Personal Copilot reads the notes, PDFs, Word and PowerPoint files you point it at, and answers questions about them in a chat. The answers come from an AI model that runs on your computer. Nothing leaves your computer unless you switch on an integration (Gmail or Google Drive) or connect an outside assistant to it.

## What it does

### Answers with the source shown

Every answer lists the files it used, so you can check it. Open a source to read the exact passage behind the answer, as the clip at the top shows.

### Says "I don't know" instead of guessing

If your documents do not hold the answer, it says so: "I don't have that information in your documents." It does not fill the gap from general knowledge.

<img src="docs/media/refusal.gif" width="720" alt="The question 'What is my dentist's phone number?' gets the reply 'I don't have that information in your documents.' and no source.">

*None of the sample documents mentions a dentist, so it says it does not know.*

### Add a folder, see exactly what it has read

Add a folder and it reads every supported file in it. The Indexed files view lists each file and the passages it keeps, so you know what it can answer from.

<img src="docs/media/add-and-inspect.gif" width="720" alt="The sample documents folder is added as a source. A notice says it finished syncing 10 files, and the Indexed files view lists each file with its passage count.">

*The ten sample documents are added, read in a few seconds, and listed one by one.*

### Stays current

Change a file, sync the folder, and ask again: the answer follows the file. Files you delete are forgotten too.

<img src="docs/media/stays-current.gif" width="720" alt="'Which day do I water the monstera?' is answered 'Every Wednesday.' from home/plants.md. After the source is synced, the same question is answered 'Every Friday.' from the same file.">

*Between the two questions, the plant note was edited from Wednesday to Friday (the edit is not on screen) and the folder synced. The same question then gets the new answer.*

**About the clips.** They are recorded from the real app and the real model, using the [sample documents](examples/sample-documents/). Time spent waiting for the model and for reading files is shortened; typing and answers play at real speed ([how they are made](docs/demo-media.md)). The answer in the clip at the top came from a warmed-up model in about one second. A typical answer takes 5 to 10 seconds; the measured times are below.

## How it works

```mermaid
flowchart LR
    A["1 · Your files<br/>notes, PDFs, Word, PowerPoint"] --> B["2 · It reads them<br/>and builds a search index<br/>on your computer"]
    B --> C["3 · You ask a question<br/>It answers from your files<br/>and shows where"]
```

The model is told to answer only from the passages it found, and to refuse when none of them holds the answer.

## Does it work?

It was tested on 42 questions with known answers, including 8 that the documents cannot answer. Each was sent to the running app, the way the chat sends it.

| Mode | Correct answers | Typical wait |
|---|---|---|
| Fast | 41 of 42 | 3.2 s |
| Medium | 41 of 42 | 2.5 s |
| High | 42 of 42 | 7.0 s |

Measured on an Apple M5 MacBook with 24 GB of memory, running `qwen3.5:9b`. Fast, Medium and High trade speed for how many passages it reads; Medium is the default. Each mode was timed in a separate run, and the wait varies by about a second between runs, so Medium can show a shorter wait than Fast. All 8 unanswerable questions got the refusal. The [full evaluation](docs/evaluation.md) has every run, the method, the question it missed, and how long the slowest answers took and how soon the first words appeared. The test badges at the top link to the automated test runs.

Two chat models have been measured on the same test: `qwen3.5:9b`, the default, and `qwen3:14b`, the earlier default, which got 40 of 42 in every mode and took 1.5 to 3.3 times as long, depending on the mode. [Choosing a chat model](docs/choosing-a-model.md) compares them in every mode, with thinking on and off, and says what each needs in memory.

## Try it

**Works on:** macOS on an Apple Silicon Mac today. Linux and Windows are planned ([#282](https://github.com/sathviktn/personal-copilot/issues/282)).

You need [Docker Desktop](https://docs.docker.com/get-docker/), [Ollama](https://ollama.com/download), [`uv`](https://docs.astral.sh/uv/) and Node 26. `make setup` checks each one and prints the fix for anything missing.

```bash
git clone https://github.com/sathviktn/personal-copilot.git && cd personal-copilot
make setup        # checks the machine, installs what is needed, downloads the model (up to about 10 GB)
make compose-up   # starts the app at http://localhost:3000
```

Open http://localhost:3000, choose **Upload → Upload folder** and pick `examples/sample-documents`. Then ask: **How much is my car insurance premium?** It should answer $912 and cite `finance/car-insurance.md`.

Dev servers, troubleshooting and every setting: [development guide](docs/development-guide.md).

## For engineers

A small modular monolith: FastAPI, PostgreSQL with pgvector, and a React 19 + TypeScript UI. Ollama serves `qwen3.5:9b` and `nomic-embed-text` on the host. Retrieval is hybrid (pgvector cosine plus Postgres full-text, fused with RRF), wiki-first with a raw-chunk fallback, and the refusal is enforced in the prompt and in code.

```mermaid
flowchart LR
    F[Folders / upload] --> I[Ingest<br/>parse · chunk · embed]
    I --> DB[(PostgreSQL + pgvector<br/>raw and wiki chunks,<br/>chats, traces)]
    DB --> W[Wiki compiler<br/>optional]
    W --> DB
    Q[React chat] -->|question| R[RagService<br/>hybrid search · wiki first]
    R --> DB
    R --> L[qwen3.5:9b via Ollama<br/>grounded prompt]
    L -->|streamed answer + citations| Q
```

<img src="docs/media/answer-trace.png" width="720" alt="The admin page's answer trace for the car insurance question: the wiki tier was empty, the raw tier returned three passages with scores 0.68, 0.48 and 0.44, the first was cited, and the stage timings add up to 1.0 s.">

*Every answer leaves a trace: tiers searched, passages with scores, what was cited, and stage timings.*

**Use it from Claude Desktop or Claude Code.** A read-only MCP server, off by default, gives other assistants three tools: search, ask and list sources. It runs over stdio, with no network port.

```bash
claude mcp add -e MCP_SERVER_ENABLED=true personal-copilot -- \
  uv run --directory /path/to/personal-copilot/backend python -m app.mcp_server
```

```mermaid
flowchart LR
    C[Claude Desktop / Claude Code] <-->|stdio| M[MCP server<br/>search · ask · list sources]
    M --> S[Same retrieval and answer services]
```

A cloud assistant connected this way receives the passages it asks for. Setup and the privacy trade-off: [docs/mcp.md](docs/mcp.md).

**Read more:** [Architecture](docs/architecture.md) · [Decisions (ADRs)](docs/adr/) · [Evaluation](docs/evaluation.md) · [Security](docs/security.md) · [API](docs/api.md) · [Configuration](docs/configuration.md) · [Development guide](docs/development-guide.md) · [Roadmap](docs/roadmap.md) · [Changelog](CHANGELOG.md) · [All docs](docs/README.md)

## Honest limits

- **Mac only today.** It is built and tested on Apple Silicon Macs; Linux and Windows are planned ([#282](https://github.com/sathviktn/personal-copilot/issues/282)).
- **A hostile document can still steer an answer sometimes.** Instructions hidden in a document are fenced off, but in a live re-check one planted note was still obeyed in 1 of 9 answers ([security](docs/security.md)).
- **It is not always right.** It missed 1 of the 42 test questions in Fast and Medium mode, one asked in different words from the document ([evaluation](docs/evaluation.md)).
- **Gmail bill reminders and Google Drive are experimental** and off by default ([bill reminders](docs/proactive-assistant.md)).
- **Answers take time.** Typically 3 to 7 seconds on the reference machine, and longer on the first question while the model loads.

## License

[MIT](LICENSE) · Issues and small pull requests welcome: [contributing](CONTRIBUTING.md) · [security policy](SECURITY.md)

## Built by

Designed and directed by Sat ([GitHub](https://github.com/sathviktn) · [LinkedIn](https://www.linkedin.com/in/sathviktn/)). Built with AI coding agents under a test-first workflow: every change passes the test suite and a measured accuracy check before it merges.
