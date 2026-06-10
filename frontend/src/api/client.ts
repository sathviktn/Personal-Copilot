/**
 * Typed fetch client for the Personal Copilot FastAPI backend.
 *
 * Every component that talks to the backend imports the `api` object
 * exported at the bottom of this file. The request helper is a thin
 * wrapper around `fetch` that:
 *
 *   - Resolves the base URL from `VITE_API_URL` (so the frontend can
 *     be pointed at a non-localhost backend without code changes).
 *   - JSON-encodes the body and sets `content-type: application/json`.
 *   - Parses the response body once, regardless of status.
 *   - Throws an `ApiError` on non-2xx with the FastAPI `detail` field
 *     extracted into `.message` so React components can surface it
 *     directly.
 *
 * The interfaces in this file mirror the Pydantic schemas in
 * `backend/app/models/schemas.py` and the ingest-status dict in
 * `backend/app/main.py`. When the Python schemas change, mirror the
 * change here.
 */

/**
 * Base URL for backend requests.
 *
 * `import.meta.env.VITE_API_URL` is injected at build time by Vite (any
 * env var prefixed with `VITE_` is exposed to client code). The default
 * matches `uvicorn`'s default bind in the README quickstart.
 */
const BASE_URL = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

/** Response body of `GET /health`. */
export interface HealthResponse {
  /** Always "ok" if the API process is running. */
  status: string;
  /** Server version string (e.g. "0.1.0"). */
  version: string;
  /** `true` if the Ollama daemon is reachable. */
  ollama: boolean;
  /** `true` if Postgres is reachable. */
  db: boolean;
}

/** Typed local-folder source config. */
export interface LocalSourceConfig {
  type: "local";
  /** Absolute filesystem path on the host running the API. */
  folder_path: string;
}

/** Typed Google Drive source config. Declared, but disabled in UI. */
export interface GoogleDriveSourceConfig {
  type: "google_drive";
  folder_id: string;
}

/** Request body of `POST /ingest`. */
export interface IngestRequest {
  source: LocalSourceConfig | GoogleDriveSourceConfig;
}

/** Response body of `POST /ingest`. Background tasks return immediately. */
export interface IngestResponse {
  /** Always "started" while ingestion runs as a background task. */
  status: string;
}

/** Request body of `POST /query`. */
export interface QueryRequest {
  /** The user's natural-language question. */
  question: string;
  /** Number of chunks to retrieve. Server bounds to 1..50. */
  top_k?: number;
}

/**
 * One citation in a query response.
 *
 * The backend currently only populates `file_path`; the optional
 * fields exist so the UI can keep working when the backend starts
 * emitting them.
 */
export interface QuerySource {
  file_path: string;
  namespace?: "raw" | "wiki" | string;
  page_number?: number | null;
  chunk_index?: number | null;
  /** Cosine similarity in [-1, 1]; 1 = identical. */
  score?: number | null;
}

/** Response body of `POST /query`. */
export interface QueryResponse {
  /** LLM-generated answer, or the verbatim refusal sentence. */
  answer: string;
  /** Citations in retrieval order (most relevant first). */
  sources: QuerySource[];
}

/** Ingest job lifecycle states. Mirrors `_ingest_status["state"]`. */
export type IngestState = "idle" | "running" | "done" | "error";

/**
 * Response body of `GET /ingest/status`.
 *
 * The frontend polls this every 1 s while an ingest is running.
 * `progress` is a 0–100 percentage; `documents_done`/`documents` is
 * surfaced as the human-readable "N/M files" line in the UI.
 */
export interface IngestStatus {
  state: IngestState;
  /** 0–100 percentage. */
  progress: number;
  /** Total files the connector found. */
  documents: number;
  /** Files whose chunks have been embedded so far. */
  documents_done: number;
  /** Total chunks written (only meaningful once state === "done"). */
  chunks: number;
  /** Short error message; null on success. */
  error: string | null;
}

/** Response body of `POST /wiki/compile`. */
export interface WikiCompileResponse {
  status: string;
  pages: number;
  chunks: number;
}

/** Response body of `GET /wiki/status`. */
export interface WikiStatus {
  state: "idle" | "running" | "done" | "error";
  pages: number;
  chunks: number;
  last_compiled_at: string | null;
  error: string | null;
}

/** Response body of `GET /watcher/status` and watcher mutations. */
export interface WatcherStatus {
  state: "idle" | "running" | "error";
  folder_path: string | null;
  last_event_path: string | null;
  error: string | null;
}

/**
 * Error thrown by `request()` on any non-2xx response.
 *
 * Carries the HTTP status and the parsed body so callers can branch
 * on either. The `.message` already includes the FastAPI `detail`
 * field if one was present.
 */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly body: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/**
 * Internal fetch wrapper. Returns the parsed JSON body on 2xx,
 * throws `ApiError` otherwise.
 *
 * @typeParam T - Expected shape of the response body.
 * @param path - Request path *relative to* `BASE_URL` (e.g. "/health").
 * @param init - Optional `fetch` init (method, body, …).
 */
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    // Default to JSON; callers that need a different content type can
    // override via `init.headers`.
    headers: { "content-type": "application/json" },
    ...init,
  });
  // Read body once. Empty bodies (204, etc.) parse to `null`.
  const text = await res.text();
  const body = text ? JSON.parse(text) : null;
  if (!res.ok) {
    // FastAPI wraps validation/business errors as `{detail: ...}`.
    // Pull it out so the UI can show something useful; fall back to
    // the HTTP status text when the server didn't bother.
    const detail =
      body && typeof body === "object" && "detail" in body
        ? String((body as { detail: unknown }).detail)
        : res.statusText;
    throw new ApiError(`${res.status} ${detail}`, res.status, body);
  }
  return body as T;
}

/**
 * The full API surface as a single object.
 *
 * Importing as `import { api } from "./api/client"` keeps call sites
 * short (`api.query(...)`) and makes mocking trivial — tests just
 * replace `api` with a stub.
 */
export const api = {
  /** Probe liveness + Ollama + DB. */
  health: () => request<HealthResponse>("/health"),

  /** Kick off a re-ingest (returns immediately, runs in background). */
  ingest: (req: IngestRequest) =>
    request<IngestResponse>("/ingest", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  /** Ask a grounded question over the indexed corpus. */
  query: (req: QueryRequest) =>
    request<QueryResponse>("/query", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  /** Poll for ingest progress. Frontend hits this once per second. */
  ingestStatus: () => request<IngestStatus>("/ingest/status"),

  /** Start a manual LLM Wiki compile in the background. */
  compileWiki: () =>
    request<WikiCompileResponse>("/wiki/compile", { method: "POST" }),

  /** Poll current LLM Wiki compiler status. */
  wikiStatus: () => request<WikiStatus>("/wiki/status"),

  /** Start the opt-in local folder watcher. */
  startWatcher: () =>
    request<WatcherStatus>("/watcher/start", { method: "POST" }),

  /** Stop the opt-in local folder watcher. */
  stopWatcher: () =>
    request<WatcherStatus>("/watcher/stop", { method: "POST" }),

  /** Poll current watcher status. */
  watcherStatus: () => request<WatcherStatus>("/watcher/status"),
};
