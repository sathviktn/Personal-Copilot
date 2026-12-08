# Demo media: clips and stills for the front page

The GIFs and PNGs in [`docs/media/`](media/) are recorded by a script against the **real** app: the real
FastAPI backend, the real local model through Ollama, and the sample documents in
[`examples/sample-documents/`](../examples/sample-documents/) indexed into a throwaway database. Nothing is
canned and no fake backend is involved. Regenerate them after a UI change with one command:

```bash
make demo-media
```

It takes about a minute on the reference machine (24 GB Apple Silicon, `qwen3:14b`). It is not part of CI or of
any default test run.

## What it produces

| File | Shows | Budget |
|---|---|---|
| `hero.gif` | A question is typed, the answer streams in with its one source, the cited file's passage is opened | ≤ 15 s |
| `refusal.gif` | A question the documents do not hold; the plain refusal | ≤ 10 s |
| `add-and-inspect.gif` | The sample folder is added as a source, it indexes, the Indexed files view lists it | ≤ 10 s |
| `stays-current.gif` | A question, then the note is edited (off screen) and the source refreshed, then the same question gets the new answer | ≤ 12 s |
| `answer-trace.png` | The answer trace for the hero question on the admin page, down to its timings | still |
| `social-preview.png` | The hero answer, 1280×640, for the repository's social preview (uploaded by hand in the repository settings) | still |
| `clips.json` | Per clip: seconds recorded, seconds kept, seconds of waiting cut | |

Every clip is the same frame: a 640×480 browser window rendered at 1.5× (960×720 pixels), light theme, a clean
browser context. The window is narrower than the app's desktop layout, so the sidebar is a drawer and the
question, answer and sources fill the frame; the 1.5× rendering keeps the text large and sharp when GitHub shows
the GIF about 830 pixels wide. Each clip holds its last frame for 2 s before it loops, and each answer stays on
screen for 1.5 s before the clip moves on. Each GIF is at most 4 MB and all media together at most 20 MB. `backend/tests/test_demo_media.py` checks the budgets, the frame size and that
`clips.json` matches the GIFs.

## What is trimmed, and what is not

While the app waits for the local model's first word, or for the folder to finish indexing, the recorder notes
the wait. When it builds the GIF, it keeps the first 0.9 s of each wait, so the "Searching your documents…"
state is still visible, and cuts the rest. Page loading before the first frame is also cut. Everything that is
kept plays at the speed it was recorded: streamed text is never sped up. `clips.json` gives the seconds cut per
clip (`trimmed_wait_s` for waiting, `trimmed_other_s` for page loading). Real answer times are measured
separately in [evaluation.md](evaluation.md) ("Performance and accuracy").

## How it works

1. [`scripts/demo_media.py`](../scripts/demo_media.py) copies the sample documents to `/tmp/copilot-demo/`.
   That folder path is visible in the "add" clip, so it is deliberately neutral. The "stays current" clip edits
   this copy, never the tracked files. The script then starts:
   - a throwaway `pgvector` container (removed afterwards);
   - the backend with `uvicorn`, from an empty working directory so no env file can be picked up. Every setting
     it needs is passed as process environment: the admin API on, with a fresh random admin value for this
     run (never printed or written), the sample copy as the only allowed ingest root, the recorder's frontend
     as the only allowed origin, and Gmail, Drive and the experimental retrieval flags off;
   - the Vite dev server, pointed at that backend.
2. It runs [`frontend/demo/clips.demo.ts`](../frontend/demo/clips.demo.ts) with
   [`frontend/playwright.demo.config.ts`](../frontend/playwright.demo.config.ts), which drives the app like a
   visitor. Each clip is captured as back-to-back screenshots at a 1.5× device scale, each listed with the time
   it was taken. Playwright's video capture and Chrome's screencast were tried first: both deliver frames in CSS
   pixels, so text came out at 1× and soft; a screenshot honours the device scale. The admin still is taken after the
   admin page is unlocked, so the admin value is never in frame (it is typed into a password field in any case).
3. It turns each clip's frames into a GIF with `ffmpeg`: a concat list plays the kept frames at a fixed 12 frames
   a second (each frame repeated until the next was taken), with one shared palette; no other encoder needed. It writes
   `clips.json`. Then it stops the servers and removes the container and the work folder.

## Requirements and overrides

`ffmpeg`, Docker, `uv`, Node with `npm ci` done in `frontend/` and Playwright's Chromium
(`npm run test:e2e:install`), and Ollama running on the host with the configured models pulled.

The default ports are chosen to avoid the app's usual ones. Each can be overridden with process environment:

| Variable | Default |
|---|---|
| `DEMO_BACKEND_PORT` | `8790` |
| `DEMO_FRONTEND_PORT` | `5790` |
| `DEMO_POSTGRES_PORT` | `55790` |
| `DEMO_POSTGRES_CONTAINER` | `personal-copilot-demo-pg` |
| `DEMO_POSTGRES_IMAGE` | `pgvector/pgvector:pg16` |
| `DEMO_WORK_DIR` | `/tmp/copilot-demo` |

The work folder is deleted after each run, so the script only ever deletes one it created (it holds a `.copilot-demo-work-dir` marker): an existing folder without the marker, the filesystem root, your home, the repository or any of their ancestors is refused and nothing is deleted.

If a run fails, the script says so and leaves the server logs in the work folder (`backend.log`,
`frontend.log`).

## Choosing the hero question

The hero question is "How much is my car insurance premium?" because it cites exactly one file, and it is the
right one. Some questions about the samples also cite a weaker, unrelated file (for example "When does my car
insurance renew?" also cites the Japan trip note), which is real behaviour but reads as a wrong source in a first
impression. Changing the question, never the product or its settings, is the only lever used.

## Sample documents

`examples/sample-documents/` holds ten everyday notes of a fictional person, taken from the golden evaluation
corpus (`backend/tests/eval/golden_corpus.py`). `backend/tests/test_sample_documents.py` keeps every file
byte-identical to its corpus entry. The corpus's prompt-injection decoy and its notes about the project and its
author are not included.
