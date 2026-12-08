/**
 * Tests for the `POST /query/stream` reader (#167).
 *
 * The reader turns a Server-Sent Events body into handler calls and one
 * final `QueryResponse`. What matters for the chat UI is how it fails:
 * failures *before the first event* are `StreamUnavailableError` (the hook
 * falls back to `POST /query`), failures *after* are `StreamFailedError`
 * (tokens are already on screen, so there is no silent retry), and an
 * abort stays an `AbortError` so Stop is never mistaken for a failure.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  StreamFailedError,
  StreamUnavailableError,
  createSseParser,
  streamQuery,
} from "./queryStream";

const encoder = new TextEncoder();

/** A fetch `Response` whose body yields `chunks` one by one. */
function sseResponse(chunks: string[], init: ResponseInit = {}): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "content-type": "text/event-stream" },
    ...init,
  });
}

function event(name: string, data: unknown): string {
  return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
}

const DONE = { answer: "Robin builds things.", sources: [{ file_path: "a.md" }] };

afterEach(() => {
  vi.restoreAllMocks();
});

describe("createSseParser", () => {
  it("reassembles events split anywhere across chunks", () => {
    const seen: { event: string; data: string }[] = [];
    const feed = createSseParser((e) => seen.push(e));

    feed("event: tok");
    feed('en\ndata: {"text":');
    feed('"a"}\n');
    feed("\nevent: done\r\ndata: {}\r\n\r\n");

    expect(seen).toEqual([
      { event: "token", data: '{"text":"a"}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("ignores comment lines and joins multi-line data", () => {
    const seen: { event: string; data: string }[] = [];
    const feed = createSseParser((e) => seen.push(e));

    feed(": keep-alive\n\nevent: token\ndata: a\ndata: b\n\n");

    expect(seen).toEqual([{ event: "token", data: "a\nb" }]);
  });
});

describe("streamQuery", () => {
  it("posts the query and reports status, tokens, then the final answer", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      sseResponse([
        event("status", { stage: "searching" }),
        event("status", { stage: "answering" }) + event("token", { text: "Robin " }),
        event("token", { text: "builds things." }),
        event("done", DONE),
      ]),
    );
    const onStatus = vi.fn();
    const onToken = vi.fn();

    const result = await streamQuery(
      "/api/query/stream",
      { question: "What?", mode: "fast" },
      { onStatus, onToken },
    );

    expect(result).toEqual(DONE);
    expect(onStatus.mock.calls).toEqual([["searching"], ["answering"]]);
    expect(onToken.mock.calls).toEqual([["Robin "], ["builds things."]]);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/query/stream");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ question: "What?", mode: "fast" });
  });

  it("reports searching again (#171) and ignores a stage it does not know", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      sseResponse([
        event("status", { stage: "searching" }),
        event("status", { stage: "searching_again" }),
        event("status", { stage: "reticulating" }),
        event("status", { stage: "answering" }),
        event("done", DONE),
      ]),
    );
    const onStatus = vi.fn();

    await streamQuery("/q", { question: "What?", mode: "medium" }, { onStatus });

    expect(onStatus.mock.calls).toEqual([["searching"], ["searching_again"], ["answering"]]);
  });

  it("is unavailable when the request itself fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));

    await expect(streamQuery("/q", { question: "q" }, {})).rejects.toBeInstanceOf(
      StreamUnavailableError,
    );
  });

  it("is unavailable on a non-2xx response", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Not Found", { status: 404 }),
    );

    await expect(streamQuery("/q", { question: "q" }, {})).rejects.toBeInstanceOf(
      StreamUnavailableError,
    );
  });

  it("is unavailable when the body ends before any event", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(sseResponse([]));

    await expect(streamQuery("/q", { question: "q" }, {})).rejects.toBeInstanceOf(
      StreamUnavailableError,
    );
  });

  it("fails with the server's message on an error event", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      sseResponse([
        event("token", { text: "Half" }),
        event("error", { message: "Please ensure Ollama is running." }),
      ]),
    );
    const onToken = vi.fn();

    const failure = streamQuery("/q", { question: "q" }, { onToken });

    await expect(failure).rejects.toBeInstanceOf(StreamFailedError);
    await expect(failure).rejects.toThrow("Please ensure Ollama is running.");
    expect(onToken).toHaveBeenCalledWith("Half");
  });

  it("fails when the stream is cut off after it started", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      sseResponse([event("token", { text: "Half" })]),
    );

    await expect(streamQuery("/q", { question: "q" }, {})).rejects.toBeInstanceOf(
      StreamFailedError,
    );
  });

  it("lets an abort through as an AbortError", async () => {
    const controller = new AbortController();
    vi.spyOn(globalThis, "fetch").mockImplementation(
      (_url, init) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () =>
            reject(new DOMException("Aborted", "AbortError")),
          );
        }),
    );

    const pending = streamQuery("/q", { question: "q" }, {}, controller.signal);
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });
});
