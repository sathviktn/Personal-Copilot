/**
 * Typed client for the system/admin API (#161), used only by the owner's
 * admin page (#185).
 *
 * This is the **only** frontend module allowed to name the `/admin` routes:
 * `backend/tests/test_admin_api.py` fails if any other non-test file under
 * `src/` does, so "what can reach the admin API" is one file to read.
 *
 * Token rules (docs/security.md §8):
 *
 * - The token is whatever the owner typed into the page. It is passed in by
 *   the caller ({@link adminApi}) and kept by `useAdmin` in React state only:
 *   never in the bundle, `localStorage`, `sessionStorage`, a URL or a log.
 * - It travels only as the `X-Admin-Token` header. Query strings carry
 *   filters, never the token, so it cannot land in server or proxy logs.
 * - Errors are the shared `ApiError` from `./client`, whose message is the
 *   status plus the backend's `detail`; the backend never echoes the token.
 *
 * The interfaces mirror the `Admin*` Pydantic models in
 * `backend/app/models/schemas.py`; keep them in step.
 */
import { request } from "./client";
import type { QuerySource } from "./client";

/** Header the backend reads the admin token from. */
export const ADMIN_TOKEN_HEADER = "X-Admin-Token";

/** Most passages read for one file; the backend's own cap is 500. */
export const ADMIN_CHUNKS_LIMIT = 500;

/** Response body of `GET /admin/stats`. */
export interface AdminStats {
  conversations: number;
  messages: number;
  sources: number;
  /** Chunk counts per namespace, e.g. `{raw: 120, wiki: 14}`. */
  chunks: Record<string, number>;
  /** Distinct files per namespace. */
  files: Record<string, number>;
  email_facts: number;
  reminders: number;
  traces: number;
  /** Live job states: `ingest`, `wiki`, `watcher` → `idle` / `running` / …. */
  jobs: Record<string, string>;
}

/** Response body of `GET /admin/config`: settings with credentials masked. */
export type AdminConfig = Record<string, unknown>;

/** One row of `GET /admin/conversations`. */
export interface AdminConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  /** Newest message time; `null` for an empty chat. */
  last_message_at: string | null;
}

/** Response body of `GET /admin/conversations`. */
export interface AdminConversationsResponse {
  conversations: AdminConversationSummary[];
  /** All chats, not just this page. */
  total: number;
}

/** One stored turn with its citations and linked trace. */
export interface AdminMessage {
  id: string;
  role: string;
  content: string;
  sources: QuerySource[];
  created_at: string;
  trace_id: string | null;
}

/** Response body of `GET /admin/conversations/{id}`. */
export interface AdminConversationDetail {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: AdminMessage[];
}

/** Namespace of an indexed chunk. */
export type AdminNamespace = "raw" | "wiki";

/** One row of `GET /admin/files`. */
export interface AdminIndexedFile {
  file_path: string;
  namespace: AdminNamespace;
  chunks: number;
}

/** One row of `GET /admin/chunks`: indexed text, never the vector. */
export interface AdminChunk {
  file_path: string;
  namespace: AdminNamespace;
  page_number: number;
  chunk_index: number;
  source_type: string;
  indexed_at: string;
  content: string;
}

/** How an answer ended (`TraceOutcome` in the backend). */
export type TraceOutcome = "answered" | "refused" | "greeting" | "error" | "stopped";
/** Routing tiers in the order they are tried. */
export type TraceTierName = "artifact" | "wiki" | "raw";

/** One row of `GET /admin/traces`. */
export interface AdminTraceSummary {
  id: string;
  created_at: string;
  question: string;
  mode: string;
  streamed: boolean;
  outcome: TraceOutcome;
  answer_tier: TraceTierName | null;
  refused: boolean;
  wiki_refused: boolean;
  total_ms: number;
  first_token_ms: number | null;
  passages: number;
  cited: number;
  conversation_id: string | null;
  message_id: string | null;
}

/**
 * One agentic retrieval check of a tier's passages (#171): the verdict, and
 * the search it led to, if any. References only (#254): the model-written
 * query is a length and a short hash, and what it said was missing is not
 * stored at all, since both can restate passage text.
 */
export interface TraceRound {
  /** The round whose passages were judged; round 1 is the ordinary search. */
  round: number;
  verdict: "sufficient" | "insufficient" | "failed" | "timeout";
  /** Characters in the query searched next; `null` when no search followed. */
  search_query_chars: number | null;
  /** First 12 hex digits of that query's SHA-256; `null` when no search. */
  search_query_hash: string | null;
  /** The search after this check was cut off by the time budget. */
  search_timed_out: boolean;
  added_passages: number;
  check_ms: number;
}

/** One routing tier that was tried. */
export interface TraceTier {
  tier: TraceTierName;
  passages: number;
  result: "empty" | "refused" | "answered" | "unfinished";
  /** Agentic checks on this tier; absent on a backend older than #171. */
  rounds?: TraceRound[];
}

/** A reference to one retrieved passage (its text is never stored). */
export interface TracePassage {
  tier: TraceTierName;
  namespace: string;
  file_path: string;
  page_number: number | null;
  chunk_index: number | null;
  score: number | null;
  rank: number;
  cited: boolean;
  /** The agentic round whose search found it (#171); absent means 1. */
  round?: number;
}

/** Milliseconds per stage; the four stages are exclusive. */
export interface TraceTimings {
  hyde_ms: number | null;
  embed_ms: number;
  retrieve_ms: number;
  generate_ms: number;
  first_token_ms: number | null;
  total_ms: number;
}

/** Response body of `GET /admin/traces/{id}`. */
export interface AdminTrace {
  id: string;
  created_at: string;
  question: string;
  mode: string;
  top_k: number;
  streamed: boolean;
  outcome: TraceOutcome;
  answer_tier: TraceTierName | null;
  refused: boolean;
  wiki_refused: boolean;
  error: string | null;
  tiers: TraceTier[];
  passages: TracePassage[];
  timings: TraceTimings;
  config: Record<string, unknown>;
  conversation_id: string | null;
  message_id: string | null;
}

/** What `DELETE /admin/index` clears. */
export type ClearIndexNamespace = AdminNamespace | "all";

/** Rows removed by a destructive admin route, by table. */
export type AdminRemoved = Record<string, number>;

/** Encode a query string from defined values only. */
function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value !== undefined) search.set(name, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

/**
 * Admin calls bound to one typed token.
 *
 * A fresh object per token keeps the token out of module scope: when the
 * page forgets it (Lock, or closing the tab) nothing here still holds it.
 */
export function adminApi(token: string) {
  /** One admin request; the token goes in the header and nowhere else. */
  const call = <T>(path: string, init?: RequestInit) =>
    request<T>(`/admin${path}`, { ...init, headers: { [ADMIN_TOKEN_HEADER]: token } });

  return {
    /** Row counts and job states; also the page's availability probe. */
    stats: () => call<AdminStats>("/stats"),
    /** Effective settings, credentials masked by the backend. */
    config: () => call<AdminConfig>("/config"),
    /** One page of chats, most recently active first. */
    conversations: (limit: number, offset: number) =>
      call<AdminConversationsResponse>(`/conversations${query({ limit, offset })}`),
    /** One chat's turns with citations and trace links. */
    conversation: (id: string) =>
      call<AdminConversationDetail>(`/conversations/${encodeURIComponent(id)}`),
    /** Every indexed file and wiki page with its chunk count. */
    files: () => call<{ files: AdminIndexedFile[] }>("/files"),
    /** One file's passages in reading order. */
    chunks: (filePath: string, namespace: AdminNamespace) =>
      call<{ chunks: AdminChunk[] }>(
        `/chunks${query({ file_path: filePath, namespace, limit: ADMIN_CHUNKS_LIMIT })}`,
      ),
    /** Recent answer traces, newest first. */
    traces: (limit: number) => call<{ traces: AdminTraceSummary[] }>(`/traces${query({ limit })}`),
    /** One full answer trace. */
    trace: (id: string) => call<AdminTrace>(`/traces/${encodeURIComponent(id)}`),
    /** Delete every chat, message and answer trace. */
    clearConversations: () => call<AdminRemoved>("/conversations", { method: "DELETE" }),
    /** Delete indexed chunks in one namespace, or everything plus sources. */
    clearIndex: (namespace: ClearIndexNamespace) =>
      call<AdminRemoved>(`/index${query({ namespace })}`, { method: "DELETE" }),
    /** Delete bill facts, reminders and the Gmail sync cursor. */
    clearReminders: () => call<AdminRemoved>("/reminders", { method: "DELETE" }),
    /** Return the install to empty; 409 while a job is writing. */
    reset: () => call<AdminRemoved>("/reset", { method: "POST" }),
  };
}

/** The bound client {@link adminApi} returns. */
export type AdminApi = ReturnType<typeof adminApi>;
