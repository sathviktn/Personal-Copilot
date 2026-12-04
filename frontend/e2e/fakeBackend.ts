/**
 * In-browser fake of the FastAPI backend for Playwright smoke tests.
 *
 * Installs one `page.route` handler that answers every backend route the
 * app calls (`/health`, `/ingest/*`, `/query`, `/conversations*`, …) from a
 * tiny in-memory state machine. Nothing leaves the browser, so the test
 * needs no backend, Postgres, or Ollama and gives the same answer every run.
 *
 * Why stub HTTP instead of only the LLM/embeddings: stubbing Ollama alone
 * would need a test hook in the backend's app code and still require
 * Postgres. The backend's RAG behaviour already has its own pytest suite;
 * this layer exists to prove the *browser* wiring end to end.
 *
 * The fake records what the UI sent (uploaded file names, query bodies) so
 * specs can assert the request contract, and it fails loudly (HTTP 599 +
 * `unexpected`) on any backend call it doesn't know about.
 */
import type { Page, Request, Route } from "@playwright/test";

/** Path prefixes owned by the backend (mirrors the Vite proxy list). */
const BACKEND_PREFIXES = [
  "/health",
  "/ingest",
  "/google-drive",
  "/wiki",
  "/watcher",
  "/query",
  "/conversations",
  "/sources",
  "/reminders",
  "/gmail",
];

/** Canned answer + citation the fake returns for every `/query`. */
export interface FakeAnswer {
  answer: string;
  sources: { file_path: string; score: number; namespace?: string }[];
}

/** Everything the fake observed, for assertions in specs. */
export interface FakeBackendLog {
  /** File names sent in multipart `POST /ingest/upload` bodies. */
  uploadedFiles: string[];
  /** Parsed JSON bodies of every `POST /query`. */
  queries: Record<string, unknown>[];
  /** Backend calls the fake had no handler for (`METHOD /path`). */
  unexpected: string[];
}

const NOW = "2026-12-03T00:00:00Z";

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function isBackendPath(pathname: string): boolean {
  return BACKEND_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

/** Pull `filename="…"` values out of a multipart body. */
function multipartFileNames(request: Request): string[] {
  const body = request.postDataBuffer()?.toString("latin1") ?? "";
  return [...body.matchAll(/name="files"; filename="([^"]+)"/g)].map((m) => m[1]);
}

/**
 * Install the fake backend on `page`. Call before `page.goto`.
 *
 * Args:
 *   page: The Playwright page to intercept.
 *   answer: What `/query` should return.
 *
 * Returns:
 *   A live log of what the UI sent.
 */
export async function installFakeBackend(
  page: Page,
  answer: FakeAnswer,
): Promise<FakeBackendLog> {
  const log: FakeBackendLog = { uploadedFiles: [], queries: [], unexpected: [] };
  // Ingest lifecycle: idle → (upload) → running for one poll → done.
  let ingestPolls = 0;
  let messageSeq = 0;

  await page.route(
    (url) => isBackendPath(url.pathname),
    async (route) => {
      const request = route.request();
      const method = request.method();
      const { pathname } = new URL(request.url());
      const key = `${method} ${pathname}`;

      switch (key) {
        case "GET /health":
          return json(route, { status: "ok", version: "e2e", ollama: true, db: true });
        case "GET /wiki/status":
          return json(route, { state: "idle", pages: 0, chunks: 0, last_compiled_at: null, error: null });
        case "GET /watcher/status":
          return json(route, { state: "idle", folder_path: null, last_event_path: null, error: null });
        case "GET /sources":
          return json(route, { sources: [] });
        // The shell polls reminders for the sidebar badge (#80); none here.
        case "GET /reminders":
          return json(route, { reminders: [] });
        // Default config: Gmail off, so every /gmail route 404s and the
        // shell hides Upcoming (#159).
        case "GET /gmail/status":
          return json(route, { detail: "Not Found" }, 404);
        case "GET /google-drive/status":
          return json(route, { connected: false, token_path: "" });
        case "GET /conversations":
          return json(route, { conversations: [] });
        case "POST /conversations":
          return json(route, { id: "conv-e2e", title: "New chat", updated_at: NOW, message_count: 0 });
        // Settings reads the server chunk defaults (#160).
        case "GET /ingest/defaults":
          return json(route, { chunk_size: 400, chunk_overlap: 50 });
        case "POST /ingest/upload":
          log.uploadedFiles.push(...multipartFileNames(request));
          ingestPolls = 0;
          return json(route, { status: "started" });
        case "GET /ingest/status": {
          ingestPolls += 1;
          const files = log.uploadedFiles.map((file_path) => ({
            file_path,
            status: "ingested",
            chunks: 3,
            error: null,
          }));
          // First poll reports progress so the UI's running state renders.
          const running = ingestPolls === 1;
          return json(route, {
            state: running ? "running" : "done",
            progress: running ? 50 : 100,
            folder_label: "Selected files",
            documents: files.length,
            documents_done: running ? 0 : files.length,
            chunks: running ? 0 : files.length * 3,
            files: running ? [] : files,
            failed: 0,
            error: null,
          });
        }
        case "POST /query":
          log.queries.push(request.postDataJSON() as Record<string, unknown>);
          return json(route, answer);
      }

      // `POST /conversations/{id}/messages` — persist and echo.
      if (method === "POST" && /^\/conversations\/[^/]+\/messages$/.test(pathname)) {
        const body = request.postDataJSON() as { role: string; content: string };
        messageSeq += 1;
        return json(route, { id: `msg-${messageSeq}`, sources: [], created_at: NOW, ...body });
      }

      log.unexpected.push(key);
      return json(route, { detail: `fake backend has no handler for ${key}` }, 599);
    },
  );

  return log;
}
