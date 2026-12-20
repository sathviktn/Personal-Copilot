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

import { streamQuery } from "./queryStream";
import type { QueryStreamHandlers } from "./queryStream";

/**
 * Base URL for backend requests.
 *
 * `import.meta.env.VITE_API_URL` is injected at build time by Vite (any
 * env var prefixed with `VITE_` is exposed to client code). The default
 * defaults to same-origin for local Vite proxying, while Docker and
 * deployed setups can still override it with `VITE_API_URL`.
 */
const BASE_URL = (import.meta.env.VITE_API_URL ?? "").replace(
  /\/+$/,
  "",
);

/** One configured Ollama model in `/health` (#207). */
export interface ModelStatus {
  role: "embedding" | "chat";
  /** Configured name, as typed after `ollama pull`. */
  name: string;
  /** `null` when Ollama could not be asked, so "missing" is never guessed. */
  present: boolean | null;
}

/**
 * Which server answers chat calls (ADR-011, #308). `model_present` is `null`
 * when the server could not be asked or lists no models. Never a key or a
 * local address; `host` names a cloud provider only (not available yet).
 */
export interface ChatStatus {
  provider: "ollama" | "openai_compatible";
  is_local: boolean;
  host: string | null;
  model: string;
  model_present: boolean | null;
}

/** Response body of `GET /health`. */
export interface HealthResponse {
  /** Always "ok" if the API process is running. */
  status: string;
  /** Server version string (e.g. "0.1.0"). */
  version: string;
  /** `true` if the Ollama daemon is reachable. */
  ollama: boolean;
  /** Ollama server version from `/api/version`; `null` when unreachable. Minimum supported: 0.23. */
  ollama_version?: string | null;
  /** `true` if Postgres is reachable. */
  db: boolean;
  /**
   * Full-text leg of hybrid search (#32): `"degraded"` means the last keyword
   * query failed and retrieval silently fell back to vector-only. Optional so
   * an older backend without the field still type-checks.
   */
  hybrid_search?: "ok" | "degraded" | "disabled";
  /** `"ExcType: message"` from the last failed full-text query, else null. */
  hybrid_search_error?: string | null;
  /** Latest ingest/sync/watcher/wiki failure since the backend started. */
  last_background_error?: BackgroundErrorInfo | null;
  /** Backend's single "show amber" flag: hybrid degraded or a recent (15 min) background error. */
  degraded?: boolean;
  /**
   * Whether the configured embedding and chat models are pulled (#207).
   * Optional so an older backend without the field still type-checks.
   */
  models?: ModelStatus[];
  /**
   * The chat model's provider (ADR-011). Optional so an older backend, or
   * the e2e fake, still type-checks; absent means Ollama, as before.
   */
  chat?: ChatStatus | null;
  /**
   * Which optional integrations the backend has switched on (#256). The shell
   * makes no `/gmail/*`, `/reminders` or `/google-drive/*` request while the
   * matching flag is false. Optional: an older backend reads as "all off".
   */
  features?: FeatureFlags;
}

/** `GET /health` `features`: optional integrations enabled on the backend. */
export interface FeatureFlags {
  /** `GMAIL_ENABLED`: Gmail sync, reminders and the Upcoming panel. */
  gmail: boolean;
  /** `GOOGLE_DRIVE_ENABLED`: the experimental Drive connector. */
  google_drive: boolean;
}

/** One captured background-job failure, as reported by `/health`. */
export interface BackgroundErrorInfo {
  /** Backend logger name of the failing module, e.g. `app.api.ingest`. */
  source: string;
  /** Log message plus exception summary, at most 300 chars. */
  message: string;
  /** ISO-8601 UTC timestamp. */
  at: string;
}

/** Typed local-folder source config. */
export interface LocalSourceConfig {
  type: "local";
  /** Absolute filesystem path on the host running the API. */
  folder_path: string;
}

/** Typed Google Drive source config. */
export interface GoogleDriveSourceConfig {
  type: "google_drive";
  folder_id: string;
}

/** Request body of `POST /ingest`. */
export interface IngestRequest {
  source: LocalSourceConfig | GoogleDriveSourceConfig;
}

/** Response body of `GET /google-drive/auth/url`. */
export interface GoogleDriveAuthUrlResponse {
  authorization_url: string;
}

/** Response body of `GET /google-drive/status`. */
export interface GoogleDriveStatus {
  connected: boolean;
  token_path: string;
}

/** Response body of `GET /gmail/auth/url` (#72). */
export interface GmailAuthUrlResponse {
  authorization_url: string;
}

/** Sync half of `GET /gmail/status` (#73, `is_syncing` added by #82). */
export interface GmailSyncStatus {
  /** State row status: `idle` | `syncing` | `error` (can be stale after a crash). */
  status: string;
  /** Whether a history cursor exists; the cursor itself is never exposed. */
  history_id_present: boolean;
  /** ISO-8601 UTC time of the last bounded full sync, or null. */
  last_full_sync_at: string | null;
  /** ISO-8601 UTC time of the last history (partial) sync, or null. */
  last_partial_sync_at: string | null;
  /** `"reauth_required"` while paused for a reconnect, else a short error. */
  last_error: string | null;
  /** Live: a sync (scheduled or manual) is running in the backend right now. */
  is_syncing: boolean;
}

/** Response body of `GET /gmail/status` (404 while `GMAIL_ENABLED=false`). */
export interface GmailStatus {
  connected: boolean;
  /** Why `connected` is false; null when connected. */
  reason: "not_connected" | "reauth_required" | null;
  token_path: string;
  sync: GmailSyncStatus;
}

/** Response body of `POST /gmail/sync` (202; 409 if a sync is running). */
export interface GmailSyncTriggerResponse {
  status: string;
}

/** Response body of `DELETE /gmail` — "Disconnect & delete Gmail data" (#82). */
export interface GmailDisconnectResponse {
  /** Google confirmed the grant is revoked. */
  revoked: boolean;
  /** Why revocation failed (offline, 4xx); local data is deleted regardless. */
  revoke_error: string | null;
  facts_deleted: number;
  reminders_deleted: number;
  /** Whether a local token file existed and was removed. */
  token_deleted: boolean;
}

/** Response body of `POST /ingest`. Background tasks return immediately. */
export interface IngestResponse {
  /** Always "started" while ingestion runs as a background task. */
  status: string;
}

/** One file row produced by an ingest job. */
export interface IngestFileResult {
  /** File path relative to the selected folder. */
  file_path: string;
  /** Whether this file was indexed or skipped with an error. */
  status: "ingested" | "failed";
  /** Number of chunks written for this file. */
  chunks: number;
  /** Short failure reason, or null for successful files. */
  error: string | null;
}

/** Retrieval depth mode sent with every query. */
export type QueryMode = "fast" | "medium" | "high";

/** Request body of `POST /query`. */
export interface QueryRequest {
  /** The user's natural-language question. */
  question: string;
  /**
   * Retrieval depth mode. Controls top_k, LLM context window, and
   * answer-style instruction on the backend. Defaults to "medium".
   */
  mode?: QueryMode;
  /**
   * Let the model think before it answers (#291). Overrides the server's
   * `LLM_THINKING` for this question; omitted means the server decides.
   * Much slower to the first word.
   */
  thinking?: boolean;
  /** Recent chat text used to improve retrieval for vague follow-ups. */
  conversation_context?: string;
  /** Files ingested from this chat, used as retrieval hints. */
  artifact_files?: string[];
}

/**
 * One citation in a query response.
 *
 * The backend currently only populates `file_path`; the optional
 * fields exist so the UI can keep working when the backend starts
 * emitting them.
 */
export interface QuerySource {
  /**
   * The user's document. One source per file since #157; a wiki-routed
   * answer names the original file the wiki page was compiled from.
   */
  file_path: string;
  /** Retrieval namespace of the file's best passage. */
  namespace?: "raw" | "wiki" | string;
  /** Location of the best passage; null when it came from a wiki page. */
  page_number?: number | null;
  chunk_index?: number | null;
  /** Cosine similarity of the best passage in [-1, 1]; 1 = identical. */
  score?: number | null;
  /**
   * How many retrieved passages came from this file (#157). Absent on
   * sources saved before #157, which were one per chunk.
   */
  passages?: number;
}

/** Response body of `POST /query`. */
export interface QueryResponse {
  /** LLM-generated answer, or the verbatim refusal sentence. */
  answer: string;
  /** Citations in retrieval order (most relevant first). */
  sources: QuerySource[];
  /**
   * Id of this answer's trace (#184), or `null` when tracing is off
   * (`TRACE_RETENTION_DAYS=0`). Optional because older backends omit it.
   * Sent back with the saved assistant message to link the two (#227).
   */
  trace_id?: string | null;
}

/**
 * Ingest job lifecycle states. Mirrors `_ingest_status["state"]`.
 *
 * Terminal states (#160): `done` (every file added), `partial` (some added,
 * some skipped — not an error; `documents` and `failed` carry the counts),
 * and `error` (nothing was added, or the job itself failed).
 */
export type IngestState = "idle" | "running" | "done" | "partial" | "error";

/** Ingest states after which polling stops and results are final. */
export const TERMINAL_INGEST_STATES: readonly IngestState[] = ["done", "partial", "error"];

/**
 * Response body of `GET /ingest/defaults` (#160): the server's chunking
 * defaults, in characters. The Settings page shows these instead of keeping
 * its own copy, so the two can't drift.
 */
export interface IngestDefaults {
  chunk_size: number;
  chunk_overlap: number;
}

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
  /** Human-readable selected folder label. */
  folder_label: string | null;
  /** Total files the connector found. */
  documents: number;
  /** Files whose chunks have been embedded so far. */
  documents_done: number;
  /** Total chunks written (only meaningful once the job is terminal). */
  chunks: number;
  /**
   * Files skipped or failed in the finished job (#160). Optional so an
   * older backend that omits it still type-checks; treat missing as 0.
   */
  failed?: number;
  /** Per-file artifact rows for the active ingest job. */
  files: IngestFileResult[];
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
  /**
   * #52: `true` when raw documents changed after the last compile (or the
   * wiki was never built), so wiki-first answers may be out of date. `null`
   * when the backend couldn't read it; optional for older backends.
   */
  stale?: boolean | null;
  /** Newest raw-chunk `indexed_at` (ISO-8601), or null with no documents. */
  raw_updated_at?: string | null;
  /** Newest wiki-chunk `indexed_at` (= last successful compile), or null. */
  wiki_updated_at?: string | null;
}

/** Response body of `GET /watcher/status` and watcher mutations. */
export interface WatcherStatus {
  state: "idle" | "running" | "error";
  folder_path: string | null;
  last_event_path: string | null;
  error: string | null;
}

/** Request body of `POST /sources`. */
export interface SourceCreateRequest {
  label: string;
  source: LocalSourceConfig | GoogleDriveSourceConfig;
}

/** Sync lifecycle for one connected source. */
export type SourceStatus = "idle" | "syncing" | "done" | "error";

/** One row in the Sources dashboard. */
export interface SourceSummary {
  id: string;
  type: "local" | "google_drive" | string;
  label: string;
  /** Folder path, or "Google Drive folder: {id}" — for display only. */
  detail: string;
  status: SourceStatus;
  /** 0-100. Only meaningful while status is "syncing". */
  progress: number;
  documents: number;
  chunks: number;
  error: string | null;
  last_synced_at: string | null;
  created_at: string;
}

/** Response body of `GET /sources`. */
export interface SourceListResponse {
  sources: SourceSummary[];
}

/** Request body of `POST /conversations`. */
export interface ConversationCreateRequest {
  title?: string;
}

/** Sidebar row for one persisted conversation. */
export interface ConversationSummary {
  id: string;
  title: string;
  updated_at: string;
  message_count: number;
}

/** Response body of `GET /conversations`. */
export interface ConversationListResponse {
  conversations: ConversationSummary[];
}

/** One persisted message in a conversation's history. */
export interface MessageOut {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  sources: QuerySource[];
  created_at: string;
}

/** Response body of `GET /conversations/{id}` — the full message history. */
export interface ConversationDetail {
  id: string;
  title: string;
  created_at: string;
  messages: MessageOut[];
}

/** Request body of `POST /conversations/{id}/messages`. */
export interface MessageCreateRequest {
  role: "user" | "assistant";
  content: string;
  sources?: QuerySource[];
  /**
   * The answer's `trace_id` (assistant turns only, #227). Links the trace
   * to this message so deleting the chat deletes it; omitted when absent.
   */
  trace_id?: string;
}

/**
 * Error thrown by `request()` on any non-2xx response.
 *
 * Carries the HTTP status and the parsed body so callers can branch
 * on either. The `.message` already includes the FastAPI `detail`
 * field if one was present.
 */
export class ApiError extends Error {
  /** HTTP status code of the failed response. */
  readonly status: number;
  /** Parsed response body (JSON, `{detail: text}`, or `null`). */
  readonly body: unknown;

  // Explicit fields instead of constructor parameter properties: the latter
  // aren't erasable syntax and `erasableSyntaxOnly` rejects them (#90).
  constructor(message: string, status: number, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

/**
 * Parse a fetch response body without assuming every failure is JSON.
 *
 * FastAPI normally returns JSON errors, but reverse proxies and dev
 * servers can return HTML or plain text. Preserving that text as
 * `detail` lets the UI show a useful `ApiError` instead of crashing on
 * a `SyntaxError`.
 */
function parseResponseBody(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return { detail: text };
  }
}

/**
 * Internal fetch wrapper. Returns the parsed JSON body on 2xx,
 * throws `ApiError` otherwise.
 *
 * Exported for `./admin.ts` (#185), the one module that calls `/admin/*`
 * and adds its `X-Admin-Token` header through `init.headers`; everything
 * else goes through the `api` objects below.
 *
 * @typeParam T - Expected shape of the response body.
 * @param path - Request path *relative to* `BASE_URL` (e.g. "/health").
 * @param init - Optional `fetch` init (method, body, …).
 */
export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    ...init,
    // Default to JSON; callers that need a different content type can
    // override via `init.headers`.
    headers: (() => {
      const h = new Headers(init?.headers);
      if (!h.has("content-type")) {
        h.set("content-type", "application/json");
      }
      return h;
    })(),
  });
  // Read body once. Empty bodies (204, etc.) parse to `null`.
  const text = await res.text();
  const body = parseResponseBody(text);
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
 * Upload browser-selected folder files to the backend.
 *
 * Browsers expose `webkitRelativePath`, not an absolute local folder
 * path. The backend reconstructs those relative paths in a temporary
 * folder and runs the normal ingestion pipeline over that temp tree.
 */
async function ingestUpload(
  files: File[],
  folderLabel: string,
  chunkSize?: number,
  chunkOverlap?: number,
) {
  const form = new FormData();
  form.append("folder_label", folderLabel);
  if (chunkSize !== undefined) form.append("chunk_size", String(chunkSize));
  if (chunkOverlap !== undefined) form.append("chunk_overlap", String(chunkOverlap));
  for (const file of files) {
    const relativePath =
      (file as File & { webkitRelativePath?: string }).webkitRelativePath ||
      file.name;
    form.append("relative_paths", relativePath);
    form.append("files", file, file.name);
  }
  const res = await fetch(`${BASE_URL}/ingest/upload`, {
    method: "POST",
    body: form,
  });
  const text = await res.text();
  const body = parseResponseBody(text);
  if (!res.ok) {
    const detail =
      body && typeof body === "object" && "detail" in body
        ? String((body as { detail: unknown }).detail)
        : res.statusText;
    throw new ApiError(`${res.status} ${detail}`, res.status, body);
  }
  return body as IngestResponse;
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

  /** Upload files from a browser folder picker and ingest them. */
  ingestUpload: (files: File[], folderLabel: string, chunkSize?: number, chunkOverlap?: number) =>
    ingestUpload(files, folderLabel, chunkSize, chunkOverlap),

  /** Fetch the OAuth browser URL used to connect a local Drive token. */
  googleDriveAuthUrl: () =>
    request<GoogleDriveAuthUrlResponse>("/google-drive/auth/url"),

  /** Poll whether a local Google Drive token has already been saved. */
  googleDriveStatus: () =>
    request<GoogleDriveStatus>("/google-drive/status"),

  /** Gmail connection + sync status; rejects with a 404 `ApiError` when disabled. */
  gmailStatus: () => request<GmailStatus>("/gmail/status"),

  /** Fetch the Gmail OAuth URL (also the Reconnect flow after weekly expiry). */
  gmailAuthUrl: () => request<GmailAuthUrlResponse>("/gmail/auth/url"),

  /** Start one Gmail sync in the background; 409 if one is already running or no account is connected. */
  gmailSyncNow: () =>
    request<GmailSyncTriggerResponse>("/gmail/sync", { method: "POST" }),

  /** Revoke Gmail access and delete every piece of Gmail-derived local data. */
  gmailDisconnect: () =>
    request<GmailDisconnectResponse>("/gmail", { method: "DELETE" }),

  /**
   * Ask a grounded question over the indexed corpus; whole answer as JSON.
   * The chat uses it only as the fallback when the stream cannot start.
   */
  query: (req: QueryRequest, signal?: AbortSignal) =>
    request<QueryResponse>("/query", {
      method: "POST",
      body: JSON.stringify(req),
      signal,
    }),

  /**
   * Ask a grounded question and receive the answer token by token (#167).
   * Resolves with the same `QueryResponse` as `query`; see `queryStream.ts`
   * for the event protocol and the error types.
   */
  queryStream: (
    req: QueryRequest,
    handlers: QueryStreamHandlers,
    signal?: AbortSignal,
  ) => streamQuery(`${BASE_URL}/query/stream`, req, handlers, signal),

  /** Poll for ingest progress. Frontend hits this once per second. */
  ingestStatus: () => request<IngestStatus>("/ingest/status"),

  /** Server chunking defaults (characters); the Settings page's source of truth. */
  ingestDefaults: () => request<IngestDefaults>("/ingest/defaults"),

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

  /** Create a persisted conversation (chats survive a page refresh). */
  createConversation: (req: ConversationCreateRequest = {}) =>
    request<ConversationSummary>("/conversations", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  /** List conversations for the sidebar, most recently active first. */
  listConversations: () =>
    request<ConversationListResponse>("/conversations"),

  /** Fetch one conversation's full ordered message history. */
  getConversation: (id: string) =>
    request<ConversationDetail>(`/conversations/${id}`),

  /** Persist one turn (user or assistant) onto a conversation. */
  appendMessage: (id: string, req: MessageCreateRequest) =>
    request<MessageOut>(`/conversations/${id}/messages`, {
      method: "POST",
      body: JSON.stringify(req),
    }),

  /** Delete a conversation; its messages cascade with it. */
  deleteConversation: (id: string) =>
    request<null>(`/conversations/${id}`, { method: "DELETE" }),

  /** Register a new source and kick off its first background sync. */
  createSource: (req: SourceCreateRequest) =>
    request<SourceSummary>("/sources", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  /** List every connected source with live sync status. */
  listSources: () => request<SourceListResponse>("/sources"),

  /** Manually re-sync one source ("refresh"). */
  syncSource: (id: string) =>
    request<SourceSummary>(`/sources/${id}/sync`, { method: "POST" }),

  /** Disconnect a source; its chunks cascade with it. */
  deleteSource: (id: string) =>
    request<null>(`/sources/${id}`, { method: "DELETE" }),
};

// ---------------------------------------------------------------------------
// Reminders (#79)
//
// Mirrors the "Reminders (#79)" block in `backend/app/models/schemas.py` and
// the Reminders section of `docs/api.md`. Kept as its own block (and its own
// `remindersApi` object) so it merges independently of the `api` object above;
// an object rather than bare functions so hook tests can `vi.spyOn` it.
// ---------------------------------------------------------------------------

/** Reminder lifecycle state; planner owns the first three, the user the rest. */
export type ReminderState =
  | "needs_review"
  | "scheduled"
  | "due"
  | "done"
  | "dismissed"
  | "snoozed";

/** One reminder for the Upcoming panel, joined with its email fact (citation). */
export interface Reminder {
  id: string;
  /** The `email_facts` row this reminder was planned from. */
  fact_id: string;
  /** e.g. "Southbank Energy: AUD 184.20 due 18 Dec 2026 (autopay)". */
  title: string;
  state: ReminderState;
  /** `YYYY-MM-DD`. For an undated `needs_review` bill: the day the email arrived. */
  due_date: string;
  /** ISO-8601 UTC instant the reminder surfaces (09:00 Melbourne, day before by default). */
  remind_at: string;
  /** ISO-8601 UTC; set while `snoozed`, `null` otherwise. */
  snooze_until: string | null;
  /** The due date had passed (local date) when last planned/confirmed/edited. */
  overdue: boolean;
  is_autopay: boolean;
  payee: string | null;
  /** Decimal string with two places ("184.20") — never a float. */
  amount: string | null;
  /** ISO 4217, upper-case. */
  currency: string | null;
  /** Validator band: "low" facts start in `needs_review`. */
  confidence: "high" | "low";
  /** Verbatim sentence from the email that grounds the amount/date. */
  evidence: string;
  sender: string;
  subject: string;
  /** ISO-8601 UTC. */
  received_at: string;
  /** Gmail ids, for an "open in Gmail" link. */
  gmail_message_id: string;
  gmail_thread_id: string;
  created_at: string;
  updated_at: string;
}

/** Response of `GET /reminders`, ordered by `remind_at`. */
export interface ReminderListResponse {
  reminders: Reminder[];
}

/**
 * Body of `PATCH /reminders/{id}`, discriminated on `action`.
 *
 * `edit` fields are optional but at least one is required; `snooze_until`
 * must include a UTC offset and be in the future (else 422). Invalid state
 * transitions come back as a 409 `ApiError` whose message is readable.
 */
export type ReminderUpdateRequest =
  | { action: "confirm" }
  | {
      action: "edit";
      payee?: string;
      /** Decimal string, e.g. "199.95". */
      amount?: string;
      currency?: string;
      /** `YYYY-MM-DD`. */
      due_date?: string;
    }
  | { action: "done" }
  | { action: "dismiss" }
  | { action: "snooze"; snooze_until: string };

/** Typed helpers for the Reminders endpoints. */
export const remindersApi = {
  /** List reminders; no `states` = everything except `dismissed`. */
  listReminders: (states: ReminderState[] = []) => {
    const params = new URLSearchParams();
    for (const state of states) params.append("state", state);
    const query = params.toString();
    return request<ReminderListResponse>(
      query ? `/reminders?${query}` : "/reminders",
    );
  },

  /** Apply one action (confirm/edit/done/dismiss/snooze); returns the updated row. */
  updateReminder: (id: string, req: ReminderUpdateRequest) =>
    request<Reminder>(`/reminders/${id}`, {
      method: "PATCH",
      body: JSON.stringify(req),
    }),
};

// ---------------------------------------------------------------------------
// Indexed files (#183)
//
// Mirrors the "Indexed files (#183)" block in `backend/app/models/schemas.py`
// and the Indexed files section of `docs/api.md`. Read-only; no body here
// carries an id, source id or embedding. An object (like `remindersApi`) so
// hook tests can `vi.spyOn` it.
// ---------------------------------------------------------------------------

/** Wiki state as the summary reports it; follows the `/wiki/status` stale rule. */
export type KnowledgeWikiState = "not_compiled" | "stale" | "up_to_date";

/** Response of `GET /knowledge/summary`: one line of "what is indexed". */
export interface KnowledgeSummary {
  /** Distinct indexed documents (the user's files, not wiki pages). */
  files: number;
  /** Passages (chunks) across those documents. */
  passages: number;
  wiki: {
    state: KnowledgeWikiState;
    /** Compiled pages, excluding the corpus index. */
    pages: number;
    /** ISO-8601 time of the last compile; null if never compiled. */
    compiled_at: string | null;
  };
}

/** One indexed document in `GET /knowledge/files`. */
export interface KnowledgeFile {
  /** Path as citations show it, e.g. `notes/a.md`. */
  file_path: string;
  passages: number;
  /** ISO-8601 time the file was last (re-)indexed. */
  indexed_at: string;
  /** Whether a compiled wiki page exists for this document. */
  has_wiki_page: boolean;
}

/** Response of `GET /knowledge/files`, ordered by path. */
export interface KnowledgeFilesResponse {
  files: KnowledgeFile[];
}

/** One passage of a document, as the retriever sees it. */
export interface KnowledgePassage {
  /** 1-based page (PDF) or slide (PPTX); always 1 for text formats. */
  page_number: number;
  chunk_index: number;
  text: string;
}

/** Response of `GET /knowledge/files/passages`: one page, in reading order. */
export interface KnowledgePassagesResponse {
  file_path: string;
  /** Every passage of the file; more exist while `offset + passages.length < total`. */
  total: number;
  offset: number;
  limit: number;
  passages: KnowledgePassage[];
}

/** Typed helpers for the read-only Indexed files endpoints. */
export const knowledgeApi = {
  /** File and passage counts plus the wiki's state. */
  summary: () => request<KnowledgeSummary>("/knowledge/summary"),

  /** Every indexed document with its passage count and wiki flag. */
  listFiles: () => request<KnowledgeFilesResponse>("/knowledge/files"),

  /**
   * One page of a document's passages. The path travels as a query
   * parameter (it contains slashes); 404 `ApiError` if it is not indexed.
   */
  passages: (filePath: string, offset: number, limit: number) => {
    const params = new URLSearchParams({
      file_path: filePath,
      offset: String(offset),
      limit: String(limit),
    });
    return request<KnowledgePassagesResponse>(`/knowledge/files/passages?${params}`);
  },
};
