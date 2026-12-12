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
 * `POST /query/stream` (#167) answers with a real Server-Sent Events body:
 * two `status` events, the answer split into word `token` events, then
 * `done`. `route.fulfill` delivers the body in one piece, so this proves
 * the browser parses the protocol and renders/persists the final answer;
 * the token-by-token timing itself is covered by the Vitest suites.
 *
 * Specs can seed persisted conversations (`options.conversations`, #186):
 * `GET /conversations` lists them with their real `message_count`,
 * `GET /conversations/{id}` returns their seeded history (empty unless a
 * spec gives `messages`, #188), and `DELETE /conversations/{id}` removes
 * one and records its id in `log.deleted`.
 *
 * The read-only Indexed files routes (#183) answer from a small in-memory
 * index: files a spec seeds (`options.indexedFiles`) plus every file
 * uploaded through `POST /ingest/upload` (3 passages each), so "upload,
 * then see it listed" works without extra setup. Passages are generated
 * text, paged by the `offset`/`limit` query exactly like the backend.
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
  "/knowledge",
  "/reminders",
  "/gmail",
  // Admin API (#185): no spec calls it, so any call fails loudly with 599.
  "/admin",
];

/** Canned answer + citation the fake returns for every `/query`. */
export interface FakeAnswer {
  answer: string;
  sources: { file_path: string; score: number; namespace?: string }[];
  /** Answer trace id (#184); defaults to `null`, i.e. tracing off. */
  trace_id?: string | null;
}

/** The answer as the real backend shapes it: `trace_id` always present. */
function answerBody(answer: FakeAnswer): FakeAnswer {
  return { trace_id: null, ...answer };
}

/** Everything the fake observed, for assertions in specs. */
export interface FakeBackendLog {
  /** File names sent in multipart `POST /ingest/upload` bodies. */
  uploadedFiles: string[];
  /** Parsed JSON bodies of every `POST /query` and `POST /query/stream`. */
  queries: Record<string, unknown>[];
  /** Which query endpoint each entry of `queries` went to. */
  queryPaths: string[];
  /** Bodies of every `POST /conversations/{id}/messages`. */
  persisted: { role: string; content: string }[];
  /** Ids sent to `DELETE /conversations/{id}`. */
  deleted: string[];
  /** Backend calls the fake had no handler for (`METHOD /path`). */
  unexpected: string[];
}

/** A persisted conversation to seed the sidebar with. */
export interface FakeConversation {
  id: string;
  title: string;
  /** Saved history returned on read; empty when omitted. */
  messages?: { role: "user" | "assistant"; content: string }[];
}

/** A document the fake knowledge index holds (#183). */
export interface FakeIndexedFile {
  file_path: string;
  /** How many passages `GET /knowledge/files/passages` serves for it. */
  passages: number;
  has_wiki_page?: boolean;
}

/** Optional state for {@link installFakeBackend}. */
export interface FakeBackendOptions {
  /** Conversations `GET /conversations` returns, most recent first. */
  conversations?: FakeConversation[];
  /** Documents already indexed before the page loads. */
  indexedFiles?: FakeIndexedFile[];
}

/** `GET /knowledge/summary` for `files`: wiki up to date if any page exists. */
function knowledgeSummary(files: FakeIndexedFile[]) {
  const pages = files.filter((file) => file.has_wiki_page).length;
  return {
    files: files.length,
    passages: files.reduce((sum, file) => sum + file.passages, 0),
    wiki: {
      state: pages > 0 ? "up_to_date" : "not_compiled",
      pages,
      compiled_at: pages > 0 ? NOW : null,
    },
  };
}

/** One `GET /knowledge/files/passages` page, or null for an unknown path. */
function knowledgePassages(files: FakeIndexedFile[], url: URL) {
  const filePath = url.searchParams.get("file_path") ?? "";
  const file = files.find((candidate) => candidate.file_path === filePath);
  if (!file) return null;
  const offset = Number(url.searchParams.get("offset") ?? 0);
  const limit = Number(url.searchParams.get("limit") ?? 20);
  const count = Math.max(0, Math.min(limit, file.passages - offset));
  return {
    file_path: filePath,
    total: file.passages,
    offset,
    limit,
    passages: Array.from({ length: count }, (_, i) => ({
      page_number: 1,
      chunk_index: offset + i,
      text: `Passage ${offset + i + 1} of ${filePath}.\nIndexed text, shown as stored.`,
    })),
  };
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

/** Encode one Server-Sent Event the way the backend does. */
function sse(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

/** The full `/query/stream` body for `answer`: status, word tokens, done. */
function streamBody(answer: FakeAnswer): string {
  const tokens = answer.answer.match(/\S+\s*/g) ?? [];
  return [
    sse("status", { stage: "searching" }),
    sse("status", { stage: "answering" }),
    ...tokens.map((text) => sse("token", { text })),
    sse("done", answerBody(answer)),
  ].join("");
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
 *   options: Seeded conversations (none by default).
 *
 * Returns:
 *   A live log of what the UI sent.
 */
export async function installFakeBackend(
  page: Page,
  answer: FakeAnswer,
  options: FakeBackendOptions = {},
): Promise<FakeBackendLog> {
  const log: FakeBackendLog = {
    uploadedFiles: [],
    queries: [],
    queryPaths: [],
    persisted: [],
    deleted: [],
    unexpected: [],
  };
  let conversations = [...(options.conversations ?? [])];
  const seededIndex = [...(options.indexedFiles ?? [])];
  /** Seeded documents plus every uploaded file, by path. */
  const indexedFiles = (): FakeIndexedFile[] => [
    ...seededIndex,
    ...log.uploadedFiles.map((file_path) => ({ file_path, passages: 3 })),
  ];
  // Ingest lifecycle: idle → (upload) → running for one poll → done.
  let ingestPolls = 0;
  let messageSeq = 0;

  await page.route(
    (url) => isBackendPath(url.pathname),
    async (route) => {
      const request = route.request();
      const method = request.method();
      const url = new URL(request.url());
      const { pathname } = url;
      const key = `${method} ${pathname}`;

      switch (key) {
        // Everything up and both models pulled (#207), so the first-run
        // guide's readiness step reads "Ready".
        case "GET /health":
          return json(route, {
            status: "ok",
            version: "e2e",
            ollama: true,
            db: true,
            models: [
              { role: "embedding", name: "nomic-embed-text", present: true },
              { role: "chat", name: "qwen3.5:9b", present: true },
            ],
            // Default config (#256): Gmail and Drive off, so the UI must not
            // call /gmail/* or /reminders at all.
            features: { gmail: false, google_drive: false },
          });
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
          return json(route, {
            conversations: conversations.map(({ id, title, messages = [] }) => ({
              id,
              title,
              updated_at: NOW,
              message_count: messages.length,
            })),
          });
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
        case "GET /knowledge/summary":
          return json(route, knowledgeSummary(indexedFiles()));
        case "GET /knowledge/files":
          return json(route, {
            files: [...indexedFiles()]
              .sort((a, b) => a.file_path.localeCompare(b.file_path))
              .map(({ file_path, passages, has_wiki_page = false }) => ({
                file_path,
                passages,
                indexed_at: NOW,
                has_wiki_page,
              })),
          });
        case "GET /knowledge/files/passages": {
          const page = knowledgePassages(indexedFiles(), url);
          return page
            ? json(route, page)
            : json(route, { detail: "File is not indexed" }, 404);
        }
        case "POST /query":
          log.queries.push(request.postDataJSON() as Record<string, unknown>);
          log.queryPaths.push(pathname);
          return json(route, answerBody(answer));
        case "POST /query/stream":
          log.queries.push(request.postDataJSON() as Record<string, unknown>);
          log.queryPaths.push(pathname);
          return route.fulfill({
            status: 200,
            contentType: "text/event-stream",
            headers: { "cache-control": "no-cache", "x-accel-buffering": "no" },
            body: streamBody(answer),
          });
      }

      // `POST /conversations/{id}/messages` — persist and echo.
      if (method === "POST" && /^\/conversations\/[^/]+\/messages$/.test(pathname)) {
        const body = request.postDataJSON() as { role: string; content: string };
        log.persisted.push(body);
        messageSeq += 1;
        return json(route, { id: `msg-${messageSeq}`, sources: [], created_at: NOW, ...body });
      }

      // Seeded conversations: seeded history on read, removal on delete.
      const conversationMatch = /^\/conversations\/([^/]+)$/.exec(pathname);
      const seeded = conversations.find((c) => c.id === conversationMatch?.[1]);
      if (seeded && method === "GET") {
        const messages = (seeded.messages ?? []).map((message, i) => ({
          id: `${seeded.id}-msg-${i + 1}`,
          sources: [],
          created_at: NOW,
          ...message,
        }));
        return json(route, { id: seeded.id, title: seeded.title, created_at: NOW, messages });
      }
      if (seeded && method === "DELETE") {
        log.deleted.push(seeded.id);
        conversations = conversations.filter((c) => c.id !== seeded.id);
        return route.fulfill({ status: 204, body: "" });
      }

      log.unexpected.push(key);
      return json(route, { detail: `fake backend has no handler for ${key}` }, 599);
    },
  );

  return log;
}
