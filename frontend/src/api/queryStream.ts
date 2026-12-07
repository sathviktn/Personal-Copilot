/**
 * Reader for `POST /query/stream`: streamed chat answers (#167).
 *
 * The backend sends Server-Sent Events: `status` (`searching`, then
 * `searching_again` when the agentic loop searches again, then
 * `answering`) before the first token, `token` text deltas, then one
 * `done` whose payload is exactly the `QueryResponse` `POST /query` would
 * return (authoritative answer + citations), or `error` with a readable
 * message. The refusal is never streamed in part, so the UI can render
 * every token it receives.
 *
 * This uses `fetch` + `ReadableStream`, not `EventSource`, because
 * `EventSource` can only GET and the query is a POST body. Failures are
 * split by *when* they happen, because the chat hook reacts differently:
 *
 * - {@link StreamUnavailableError}: nothing was received (network error,
 *   non-2xx, empty body). Nothing is on screen yet, so the hook retries
 *   once via the JSON endpoint (e.g. an older backend without the route).
 * - {@link StreamFailedError}: the stream started and then failed or was
 *   cut off. Tokens are already visible, so there is no silent retry.
 * - An abort (the Stop button) is rethrown untouched as an `AbortError`.
 */
import type { QueryRequest, QueryResponse } from "./client";

/**
 * What the server is doing before the first token. `searching_again` comes
 * from the agentic retrieval loop (#171): the first search fell short and
 * the server is searching with a rewritten query.
 */
export type StreamStage = "searching" | "searching_again" | "answering";

/** Every stage this client can name; anything else is ignored. */
const STREAM_STAGES: readonly string[] = ["searching", "searching_again", "answering"];

/** Narrow a `status` payload to a known stage (a newer server may add more). */
function isStreamStage(stage: unknown): stage is StreamStage {
  return typeof stage === "string" && STREAM_STAGES.includes(stage);
}

/** Callbacks for the incremental parts of a streamed answer. */
export interface QueryStreamHandlers {
  /** A `status` event; may repeat (the UI treats it as idempotent). */
  onStatus?: (stage: StreamStage) => void;
  /** A `token` event: text to append to the pending answer. */
  onToken?: (text: string) => void;
}

/** The stream could not start; nothing was received. Safe to fall back. */
export class StreamUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StreamUnavailableError";
  }
}

/** The stream started, then failed; `message` is readable for the user. */
export class StreamFailedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StreamFailedError";
  }
}

/** One raw Server-Sent Event: its name and its (joined) `data` lines. */
export interface SseEvent {
  event: string;
  data: string;
}

/**
 * Build an incremental SSE parser: feed it decoded text in any chunking
 * and it calls `onEvent` once per complete event (blank-line terminated).
 *
 * Handles `\n` and `\r\n` line endings, `:` comment lines (keep-alives)
 * and multi-line `data:`; a partial event stays buffered until the rest
 * arrives.
 */
export function createSseParser(onEvent: (event: SseEvent) => void) {
  let buffer = "";
  return (chunk: string) => {
    buffer += chunk.replace(/\r\n/g, "\n");
    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf("\n\n");
      let event = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith(":")) continue; // comment / keep-alive
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        // The spec allows one optional space after the colon.
        const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "event") event = value;
        if (field === "data") data.push(value);
      }
      if (data.length > 0) onEvent({ event, data: data.join("\n") });
    }
  };
}

/**
 * True for the `AbortError` a fetch or reader throws after `abort()`.
 *
 * Checked by name: a `DOMException` is not an `Error` instance in every
 * environment (jsdom's is not), so `instanceof` would miss it.
 */
export function isAbortError(err: unknown): boolean {
  return (
    typeof err === "object" &&
    err !== null &&
    (err as { name?: unknown }).name === "AbortError"
  );
}

/** Open the stream; anything that goes wrong here means "unavailable". */
async function openStream(
  url: string,
  req: QueryRequest,
  signal?: AbortSignal,
): Promise<ReadableStreamDefaultReader<Uint8Array>> {
  let res: Response;
  try {
    res = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify(req),
      signal,
    });
  } catch (err) {
    if (isAbortError(err)) throw err;
    throw new StreamUnavailableError(err instanceof Error ? err.message : String(err));
  }
  if (!res.ok || !res.body) {
    throw new StreamUnavailableError(`${res.status} ${res.statusText}`.trim());
  }
  return res.body.getReader();
}

/**
 * POST a question to the stream endpoint, report progress through
 * `handlers`, and resolve with the final `done` payload.
 *
 * @param url - Full URL of `POST /query/stream` (the client adds its base).
 * @param req - Same body as `POST /query`.
 * @param handlers - Status and token callbacks, called in arrival order.
 * @param signal - Aborting it rejects with an `AbortError` and closes the
 *   connection, which stops generation on the server.
 */
export async function streamQuery(
  url: string,
  req: QueryRequest,
  handlers: QueryStreamHandlers,
  signal?: AbortSignal,
): Promise<QueryResponse> {
  const reader = await openStream(url, req, signal);
  const decoder = new TextDecoder();
  // An object, not loose `let`s: the parser callback assigns these, and
  // TypeScript's narrowing cannot see assignments made inside a closure.
  const state: { started: boolean; final: QueryResponse | null; failure: string | null } =
    { started: false, final: null, failure: null };
  const feed = createSseParser(({ event, data }) => {
    state.started = true;
    const payload = JSON.parse(data) as Record<string, unknown>;
    if (event === "status") {
      // An unknown stage would render an empty label; skip it instead.
      if (isStreamStage(payload.stage)) handlers.onStatus?.(payload.stage);
    }
    else if (event === "token") handlers.onToken?.(String(payload.text ?? ""));
    else if (event === "done") state.final = payload as unknown as QueryResponse;
    else if (event === "error") state.failure = String(payload.message ?? "The answer failed.");
  });
  while (state.final === null && state.failure === null) {
    const { done, value } = await reader.read();
    if (done) {
      feed(decoder.decode() + "\n\n"); // flush a last event missing its blank line
      break;
    }
    // `stream: true` keeps a multi-byte character split across chunks intact.
    feed(decoder.decode(value, { stream: true }));
  }
  // `done`/`error` is the last event; release the connection either way.
  reader.cancel().catch(() => undefined);
  if (state.failure !== null) throw new StreamFailedError(state.failure);
  if (state.final !== null) return state.final;
  if (!state.started) throw new StreamUnavailableError("The stream ended before it started.");
  throw new StreamFailedError("The answer was cut off. Please try again.");
}
