/**
 * Tests for conversation persistence in `useChat`.
 *
 * Chats must survive a refresh: existing conversations load from the
 * backend on mount, a chat's full history hydrates lazily on first
 * selection, and every sent message mirrors to Postgres via
 * `POST /conversations/{id}/messages` (lazily creating the backend row
 * on a chat's first message). Whichever chat becomes active loads its
 * history exactly once, and a question sent before it arrives keeps it (#188).
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type {
  ConversationDetail,
  ConversationListResponse,
  ConversationSummary,
  MessageOut,
  QueryResponse,
} from "../api/client";
import {
  StreamFailedError,
  StreamUnavailableError,
} from "../api/queryStream";
import type { QueryStreamHandlers } from "../api/queryStream";
import { useChat } from "./useChat";

function summary(overrides: Partial<ConversationSummary> = {}): ConversationSummary {
  return {
    id: "backend-1",
    title: "Existing chat",
    updated_at: "2026-07-17T00:00:00Z",
    message_count: 2,
    ...overrides,
  };
}

function messageOut(overrides: Partial<MessageOut> = {}): MessageOut {
  return {
    id: "msg-1",
    role: "user",
    content: "hello",
    sources: [],
    created_at: "2026-07-17T00:00:00Z",
    ...overrides,
  };
}

describe("useChat conversation persistence", () => {
  beforeEach(() => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [],
    } satisfies ConversationListResponse);
    // These tests exercise the JSON path: the stream is "unavailable", so
    // useChat falls back to `api.query` exactly as it would against an
    // older backend.
    vi.spyOn(api, "queryStream").mockRejectedValue(
      new StreamUnavailableError("no stream"),
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads existing conversations from the backend on mount", async () => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [summary({ id: "backend-1", title: "First" })],
    });
    vi.spyOn(api, "getConversation").mockResolvedValue({
      id: "backend-1",
      title: "First",
      created_at: "2026-07-17T00:00:00Z",
      messages: [
        messageOut({ id: "m1", role: "user", content: "Hi there" }),
      ],
    } satisfies ConversationDetail);

    const { result } = renderHook(() => useChat());

    // The initial placeholder chat also has length 1, so wait for the
    // backend-loaded conversation specifically rather than any length-1 state.
    await waitFor(() => {
      expect(result.current.conversations[0]?.backendId).toBe("backend-1");
    });
    expect(result.current.conversations).toHaveLength(1);
    expect(result.current.conversations[0]?.title).toBe("First");
    // The active (first) conversation hydrates its messages immediately.
    await waitFor(() => {
      expect(result.current.activeConversation?.messages).toHaveLength(1);
    });
    expect(result.current.activeConversation?.messages[0]?.content).toBe(
      "Hi there",
    );
  });

  it("does not let 'New chat' reuse a persisted chat that hasn't hydrated yet", async () => {
    // Regression test: GET /conversations resolves fast, but the follow-up
    // GET /conversations/{id} (hydration) can still be in flight when the
    // user clicks "New chat". Before the fix, an unhydrated chat's
    // `messages` array is [] indistinguishably from a genuinely empty
    // placeholder, so `newChat()` silently reused someone's real chat.
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [summary({ id: "backend-1", message_count: 2 })],
    });
    let resolveHydration: (detail: ConversationDetail) => void = () => undefined;
    vi.spyOn(api, "getConversation").mockImplementation(
      () =>
        new Promise<ConversationDetail>((resolve) => {
          resolveHydration = resolve;
        }),
    );

    const { result } = renderHook(() => useChat());

    // The list has loaded (message_count known) but hydration is still
    // pending — this is exactly the click-immediately-after-load window.
    await waitFor(() =>
      expect(result.current.conversations[0]?.backendId).toBe("backend-1"),
    );
    expect(result.current.activeConversation?.hydrated).toBe(false);

    let created = false;
    act(() => {
      created = result.current.newChat();
    });

    expect(created).toBe(true);
    expect(result.current.conversations).toHaveLength(2);
    expect(result.current.activeConversation?.backendId).toBeUndefined();
    expect(result.current.activeConversation?.messages).toHaveLength(0);

    // Let hydration resolve afterward — must not retroactively disturb the
    // now-active fresh chat.
    resolveHydration({
      id: "backend-1",
      title: "Existing chat",
      created_at: "2026-07-17T00:00:00Z",
      messages: [
        messageOut({ id: "m1", content: "Hi there" }),
        messageOut({ id: "m2", role: "assistant", content: "Hello!" }),
      ],
    });
    await waitFor(() => {
      const old = result.current.conversations.find((c) => c.id === "backend-1");
      expect(old?.hydrated).toBe(true);
    });
    expect(result.current.activeConversation?.backendId).toBeUndefined();
  });

  it("lazily hydrates a conversation's history on first selection", async () => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [
        summary({ id: "backend-1", title: "First" }),
        summary({ id: "backend-2", title: "Second" }),
      ],
    });
    vi.spyOn(api, "getConversation").mockImplementation(async (id: string) => ({
      id,
      title: id === "backend-1" ? "First" : "Second",
      created_at: "2026-07-17T00:00:00Z",
      messages:
        id === "backend-2"
          ? [messageOut({ id: "m2", content: "Second chat message" })]
          : [],
    }));

    const { result } = renderHook(() => useChat());

    await waitFor(() => {
      expect(result.current.conversations).toHaveLength(2);
    });

    act(() => {
      result.current.selectConversation("backend-2");
    });

    await waitFor(() => {
      const active = result.current.activeConversation;
      expect(active?.id).toBe("backend-2");
      expect(active?.messages).toHaveLength(1);
    });
    expect(result.current.activeConversation?.messages[0]?.content).toBe(
      "Second chat message",
    );
  });

  it("lazily creates a backend conversation on a chat's first message", async () => {
    vi.spyOn(api, "createConversation").mockResolvedValue(
      summary({ id: "new-backend-id", title: "New chat" }),
    );
    vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "The answer.",
      sources: [],
    } satisfies QueryResponse);

    const { result } = renderHook(() => useChat());

    await waitFor(() => expect(result.current.conversations).toHaveLength(1));

    act(() => {
      result.current.setInput("What is Robin building?");
    });
    await act(async () => {
      await result.current.sendMessage();
    });

    expect(api.createConversation).toHaveBeenCalledTimes(1);
    expect(api.appendMessage).toHaveBeenCalledWith("new-backend-id", {
      role: "user",
      content: "What is Robin building?",
    });
    expect(api.appendMessage).toHaveBeenCalledWith("new-backend-id", {
      role: "assistant",
      content: "The answer.",
      sources: [],
    });
    expect(result.current.activeConversation?.backendId).toBe(
      "new-backend-id",
    );
  });

  it("deletes a conversation locally and on the backend", async () => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [
        summary({ id: "backend-1", title: "First" }),
        summary({ id: "backend-2", title: "Second" }),
      ],
    });
    vi.spyOn(api, "getConversation").mockImplementation(async (id: string) => ({
      id,
      title: id === "backend-1" ? "First" : "Second",
      created_at: "2026-07-17T00:00:00Z",
      messages: [],
    }));
    const deleteSpy = vi
      .spyOn(api, "deleteConversation")
      .mockResolvedValue(null);

    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.conversations).toHaveLength(2));

    await act(async () => {
      await result.current.deleteConversation("backend-1");
    });

    expect(deleteSpy).toHaveBeenCalledWith("backend-1");
    expect(result.current.conversations).toHaveLength(1);
    expect(result.current.conversations[0]?.id).toBe("backend-2");
    // The deleted chat was active; the remaining one takes over.
    expect(result.current.activeId).toBe("backend-2");
  });

  it("deleting the last conversation leaves a fresh empty placeholder", async () => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [summary({ id: "backend-1", title: "Only chat" })],
    });
    vi.spyOn(api, "getConversation").mockResolvedValue({
      id: "backend-1",
      title: "Only chat",
      created_at: "2026-07-17T00:00:00Z",
      messages: [],
    });
    vi.spyOn(api, "deleteConversation").mockResolvedValue(null);

    const { result } = renderHook(() => useChat());
    await waitFor(() =>
      expect(result.current.conversations[0]?.backendId).toBe("backend-1"),
    );

    await act(async () => {
      await result.current.deleteConversation("backend-1");
    });

    expect(result.current.conversations).toHaveLength(1);
    const placeholder = result.current.conversations[0];
    expect(placeholder?.backendId).toBeUndefined();
    expect(placeholder?.messages).toHaveLength(0);
    expect(result.current.activeId).toBe(placeholder?.id);
  });

  it("does not call the backend when deleting a purely local chat", async () => {
    const deleteSpy = vi.spyOn(api, "deleteConversation");

    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.conversations).toHaveLength(1));
    const localId = result.current.conversations[0]!.id;

    await act(async () => {
      await result.current.deleteConversation(localId);
    });

    expect(deleteSpy).not.toHaveBeenCalled();
    // A fresh placeholder replaces the deleted local chat.
    expect(result.current.conversations).toHaveLength(1);
    expect(result.current.conversations[0]?.id).not.toBe(localId);
  });

  it("reuses an existing backend conversation for later messages", async () => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [summary({ id: "backend-1" })],
    });
    vi.spyOn(api, "getConversation").mockResolvedValue({
      id: "backend-1",
      title: "Existing chat",
      created_at: "2026-07-17T00:00:00Z",
      messages: [],
    });
    const createSpy = vi.spyOn(api, "createConversation");
    vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "Reply.",
      sources: [],
    } satisfies QueryResponse);

    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.conversations).toHaveLength(1));

    act(() => {
      result.current.setInput("Second question");
    });
    await act(async () => {
      await result.current.sendMessage();
    });

    expect(createSpy).not.toHaveBeenCalled();
    expect(api.appendMessage).toHaveBeenCalledWith(
      "backend-1",
      expect.objectContaining({ role: "user", content: "Second question" }),
    );
  });
});

/**
 * A controllable stand-in for `api.queryStream`: the test drives handler
 * calls and decides when (and how) the stream ends. Aborting the signal
 * rejects with an `AbortError`, like `fetch` does.
 */
function controllableStream() {
  const state: {
    handlers: QueryStreamHandlers;
    resolve: (res: QueryResponse) => void;
    reject: (err: unknown) => void;
  } = { handlers: {}, resolve: () => undefined, reject: () => undefined };
  vi.spyOn(api, "queryStream").mockImplementation(
    (_req, handlers, signal) =>
      new Promise<QueryResponse>((resolve, reject) => {
        state.handlers = handlers;
        state.resolve = resolve;
        state.reject = reject;
        signal?.addEventListener("abort", () =>
          reject(new DOMException("Aborted", "AbortError")),
        );
      }),
  );
  return state;
}

/** Render the hook with a persisted chat and send one question. */
async function sendQuestion() {
  vi.spyOn(api, "createConversation").mockResolvedValue(
    summary({ id: "chat-1", title: "New chat" }),
  );
  vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
  const hook = renderHook(() => useChat());
  await waitFor(() => expect(hook.result.current.conversations).toHaveLength(1));
  act(() => {
    hook.result.current.setInput("What does Robin build?");
  });
  let sent: Promise<void> = Promise.resolve();
  act(() => {
    sent = hook.result.current.sendMessage();
  });
  await waitFor(() => expect(api.queryStream).toHaveBeenCalledTimes(1));
  return { ...hook, sent };
}

/** Assistant persistence calls (the user turn is persisted separately). */
function assistantPersists() {
  return vi
    .mocked(api.appendMessage)
    .mock.calls.filter(([, body]) => body.role === "assistant");
}

function lastMessage(result: { current: ReturnType<typeof useChat> }) {
  return result.current.activeConversation?.messages.at(-1);
}

describe("useChat streamed answers (#167)", () => {
  beforeEach(() => {
    vi.spyOn(api, "listConversations").mockResolvedValue({ conversations: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("holds 'searching again' until the first token (#251)", async () => {
    // The server sends `searching_again` right before a ~20 ms search and
    // `answering` right after it, so letting `answering` replace it erased
    // the label in the same instant and nobody ever saw it.
    const stream = controllableStream();
    const { result } = await sendQuestion();

    expect(result.current.streamStatus).toBe("searching");
    act(() => stream.handlers.onStatus?.("searching_again"));
    expect(result.current.streamStatus).toBe("searching_again");
    act(() => stream.handlers.onStatus?.("answering"));
    expect(result.current.streamStatus).toBe("searching_again");

    act(() => stream.handlers.onToken?.("Robin"));
    expect(result.current.streamStatus).toBeNull();
  });

  it("shows the status before the first token, then renders tokens as they arrive", async () => {
    const stream = controllableStream();
    const { result, sent } = await sendQuestion();

    expect(result.current.loading).toBe(true);
    expect(result.current.streamStatus).toBe("searching");
    act(() => stream.handlers.onStatus?.("answering"));
    expect(result.current.streamStatus).toBe("answering");
    expect(lastMessage(result)?.role).toBe("user");

    act(() => stream.handlers.onToken?.("Robin "));
    expect(result.current.streamStatus).toBeNull();
    expect(lastMessage(result)).toMatchObject({
      role: "assistant",
      content: "Robin ",
      streaming: true,
    });
    const pendingId = lastMessage(result)?.id;

    act(() => stream.handlers.onToken?.("builds a copilot."));
    expect(lastMessage(result)?.content).toBe("Robin builds a copilot.");
    // Same message grows in place: one bubble, stable key.
    expect(lastMessage(result)?.id).toBe(pendingId);
    expect(assistantPersists()).toHaveLength(0);

    await act(async () => {
      stream.resolve({
        answer: "Robin builds a copilot.",
        sources: [{ file_path: "notes/sat.md" }],
      });
      await sent;
    });

    expect(lastMessage(result)).toMatchObject({
      id: pendingId,
      content: "Robin builds a copilot.",
      sources: [{ file_path: "notes/sat.md" }],
      streaming: false,
    });
    expect(result.current.loading).toBe(false);
    expect(assistantPersists()).toEqual([
      [
        "chat-1",
        {
          role: "assistant",
          content: "Robin builds a copilot.",
          sources: [{ file_path: "notes/sat.md" }],
        },
      ],
    ]);
  });

  it("replaces the streamed text with the authoritative final answer", async () => {
    const stream = controllableStream();
    const { result, sent } = await sendQuestion();

    act(() => stream.handlers.onToken?.("Draft  text "));
    await act(async () => {
      stream.resolve({ answer: "Draft text", sources: [] });
      await sent;
    });

    expect(lastMessage(result)?.content).toBe("Draft text");
  });

  it("Stop keeps the partial answer, marks it stopped and persists it once", async () => {
    const stream = controllableStream();
    const { result, sent } = await sendQuestion();

    act(() => stream.handlers.onToken?.("Partial answer"));
    await act(async () => {
      result.current.stopGeneration();
      await sent;
    });

    expect(lastMessage(result)).toMatchObject({
      role: "assistant",
      content: "Partial answer",
      stopped: true,
      streaming: false,
    });
    expect(result.current.loading).toBe(false);
    expect(assistantPersists()).toEqual([
      ["chat-1", { role: "assistant", content: "Partial answer", sources: [] }],
    ]);
  });

  it("Stop before the first token adds and persists nothing", async () => {
    controllableStream();
    const { result, sent } = await sendQuestion();

    await act(async () => {
      result.current.stopGeneration();
      await sent;
    });

    expect(lastMessage(result)?.role).toBe("user");
    expect(result.current.loading).toBe(false);
    expect(assistantPersists()).toHaveLength(0);
  });

  it("an error mid-stream keeps the partial text with a readable message", async () => {
    const stream = controllableStream();
    const { result, sent } = await sendQuestion();

    act(() => stream.handlers.onToken?.("Half an"));
    await act(async () => {
      stream.reject(new StreamFailedError("Please ensure Ollama is running."));
      await sent;
    });

    expect(lastMessage(result)).toMatchObject({
      content: "Half an",
      error: "Please ensure Ollama is running.",
      streaming: false,
    });
    expect(result.current.loading).toBe(false);
    // Failed answers are not persisted, matching the JSON path.
    expect(assistantPersists()).toHaveLength(0);
  });

  it("an error before any token shows the error as the reply", async () => {
    const stream = controllableStream();
    const { result, sent } = await sendQuestion();

    await act(async () => {
      stream.reject(new StreamFailedError("Please ensure Ollama is running."));
      await sent;
    });

    expect(lastMessage(result)?.content).toBe(
      "Error: Please ensure Ollama is running.",
    );
    expect(assistantPersists()).toHaveLength(0);
  });

  it("falls back to POST /query when the stream is unavailable", async () => {
    vi.spyOn(api, "queryStream").mockRejectedValue(
      new StreamUnavailableError("404"),
    );
    vi.spyOn(api, "query").mockResolvedValue({ answer: "From JSON.", sources: [] });
    vi.spyOn(api, "createConversation").mockResolvedValue(summary({ id: "chat-1" }));
    vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.conversations).toHaveLength(1));

    act(() => result.current.setInput("Question"));
    await act(async () => {
      await result.current.sendMessage();
    });

    expect(api.query).toHaveBeenCalledTimes(1);
    expect(lastMessage(result)?.content).toBe("From JSON.");
    expect(assistantPersists()).toHaveLength(1);
  });
});

describe("useChat links each answer trace to its saved message (#227)", () => {
  beforeEach(() => {
    vi.spyOn(api, "listConversations").mockResolvedValue({ conversations: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sends the trace_id from the stream's done event", async () => {
    const stream = controllableStream();
    const { sent } = await sendQuestion();

    await act(async () => {
      stream.resolve({ answer: "Robin builds.", sources: [], trace_id: "trace-1" });
      await sent;
    });

    expect(assistantPersists()).toEqual([
      [
        "chat-1",
        {
          role: "assistant",
          content: "Robin builds.",
          sources: [],
          trace_id: "trace-1",
        },
      ],
    ]);
  });

  it("sends the trace_id from POST /query when the stream is unavailable", async () => {
    vi.spyOn(api, "queryStream").mockRejectedValue(
      new StreamUnavailableError("404"),
    );
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "From JSON.",
      sources: [],
      trace_id: "trace-2",
    });
    vi.spyOn(api, "createConversation").mockResolvedValue(summary({ id: "chat-1" }));
    vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.conversations).toHaveLength(1));

    act(() => result.current.setInput("Question"));
    await act(async () => {
      await result.current.sendMessage();
    });

    expect(assistantPersists()[0]?.[1]).toMatchObject({ trace_id: "trace-2" });
  });

  it.each([
    ["null (tracing off)", { trace_id: null }],
    ["missing (older backend)", {}],
  ])("sends no trace_id when it is %s", async (_label, extra) => {
    const stream = controllableStream();
    const { sent } = await sendQuestion();

    await act(async () => {
      stream.resolve({ answer: "Robin builds.", sources: [], ...extra });
      await sent;
    });

    const [[, body]] = assistantPersists();
    expect(body).toEqual({ role: "assistant", content: "Robin builds.", sources: [] });
    expect("trace_id" in body).toBe(false);
  });

  it("a stopped answer has no trace_id to send", async () => {
    const stream = controllableStream();
    const { result, sent } = await sendQuestion();

    act(() => stream.handlers.onToken?.("Partial"));
    await act(async () => {
      result.current.stopGeneration();
      await sent;
    });

    const [[, body]] = assistantPersists();
    expect("trace_id" in body).toBe(false);
  });
});

describe("useChat hydrates whichever chat becomes active (#188)", () => {
  /** History the fake backend returns for `backend-2`. */
  const secondHistory = [
    messageOut({ id: "s1", role: "user", content: "Earlier question" }),
    messageOut({ id: "s2", role: "assistant", content: "Earlier answer" }),
  ];

  function detail(id: string): ConversationDetail {
    return {
      id,
      title: id === "backend-1" ? "First" : "Second",
      created_at: "2026-07-17T00:00:00Z",
      messages: id === "backend-2" ? secondHistory : [],
    };
  }

  beforeEach(() => {
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [
        summary({ id: "backend-1", title: "First", message_count: 0 }),
        summary({ id: "backend-2", title: "Second", message_count: 2 }),
      ],
    });
    vi.spyOn(api, "queryStream").mockRejectedValue(new StreamUnavailableError("no stream"));
    vi.spyOn(api, "deleteConversation").mockResolvedValue(null);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  /** Render and wait until the first chat has hydrated on load. */
  async function renderLoaded() {
    const hook = renderHook(() => useChat());
    await waitFor(() => expect(hook.result.current.activeConversation?.hydrated).toBe(true));
    return hook;
  }

  it("loads only the first chat's history on mount", async () => {
    const getSpy = vi.spyOn(api, "getConversation").mockImplementation(async (id) => detail(id));

    const { result } = await renderLoaded();

    expect(getSpy).toHaveBeenCalledTimes(1);
    expect(getSpy).toHaveBeenCalledWith("backend-1");
    // The other chat stays a summary with its real count until opened.
    const second = result.current.conversations.find((c) => c.id === "backend-2");
    expect(second?.hydrated).toBe(false);
    expect(second?.messageCount).toBe(2);
  });

  it("deleting the active chat loads the history of the chat that takes over", async () => {
    const getSpy = vi.spyOn(api, "getConversation").mockImplementation(async (id) => detail(id));
    const { result } = await renderLoaded();

    await act(async () => {
      await result.current.deleteConversation("backend-1");
    });

    await waitFor(() => {
      expect(result.current.activeConversation?.id).toBe("backend-2");
      expect(result.current.activeConversation?.messages.map((m) => m.content)).toEqual([
        "Earlier question",
        "Earlier answer",
      ]);
    });
    expect(result.current.activeConversation?.hydrated).toBe(true);
    expect(getSpy).toHaveBeenCalledWith("backend-2");
  });

  it("deleting a chat that is not active fetches nothing", async () => {
    const getSpy = vi.spyOn(api, "getConversation").mockImplementation(async (id) => detail(id));
    const { result } = await renderLoaded();

    await act(async () => {
      await result.current.deleteConversation("backend-2");
    });

    expect(result.current.activeId).toBe("backend-1");
    expect(getSpy).toHaveBeenCalledTimes(1);
  });

  it("starting a new chat fetches nothing", async () => {
    const getSpy = vi.spyOn(api, "getConversation").mockImplementation(async (id) => detail(id));
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [summary({ id: "backend-2", title: "Second", message_count: 2 })],
    });
    const { result } = await renderLoaded();

    act(() => {
      result.current.newChat();
    });

    expect(result.current.activeConversation?.backendId).toBeUndefined();
    expect(getSpy).toHaveBeenCalledTimes(1);
  });

  it("selecting a chat twice while it loads fetches its history once", async () => {
    let resolveSecond: (d: ConversationDetail) => void = () => undefined;
    const getSpy = vi.spyOn(api, "getConversation").mockImplementation((id) =>
      id === "backend-2"
        ? new Promise<ConversationDetail>((resolve) => {
            resolveSecond = resolve;
          })
        : Promise.resolve(detail(id)),
    );
    const { result } = await renderLoaded();

    act(() => {
      result.current.selectConversation("backend-2");
    });
    act(() => {
      result.current.selectConversation("backend-2");
    });
    await act(async () => {
      resolveSecond(detail("backend-2"));
    });

    expect(getSpy.mock.calls.filter(([id]) => id === "backend-2")).toHaveLength(1);
    expect(result.current.activeConversation?.messages).toHaveLength(2);
  });

  it("a question sent before the history arrives keeps that history and the new turn", async () => {
    let resolveSecond: (d: ConversationDetail) => void = () => undefined;
    vi.spyOn(api, "getConversation").mockImplementation((id) =>
      id === "backend-2"
        ? new Promise<ConversationDetail>((resolve) => {
            resolveSecond = resolve;
          })
        : Promise.resolve(detail(id)),
    );
    vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    const querySpy = vi
      .spyOn(api, "query")
      .mockResolvedValue({ answer: "New answer", sources: [] } satisfies QueryResponse);
    const { result } = await renderLoaded();

    // Delete the active chat: "Second" takes over, its history still loading.
    await act(async () => {
      await result.current.deleteConversation("backend-1");
    });
    expect(result.current.activeConversation?.hydrated).toBe(false);

    act(() => {
      result.current.setInput("Follow-up question");
    });
    let sent: Promise<void> = Promise.resolve();
    act(() => {
      sent = result.current.sendMessage();
    });
    // The history arrives late, after the question was sent.
    await act(async () => {
      resolveSecond(detail("backend-2"));
      await sent;
    });

    const active = result.current.activeConversation;
    expect(active?.messages.map((m) => m.content)).toEqual([
      "Earlier question",
      "Earlier answer",
      "Follow-up question",
      "New answer",
    ]);
    // The chat keeps its title: a follow-up is not a first message.
    expect(active?.title).toBe("Second");
    // Retrieval hints see the real history, not an empty chat.
    expect(querySpy.mock.calls[0]?.[0].conversation_context).toContain("Earlier question");
  });

  it("a failed history load is not marked loaded and retries on the next select", async () => {
    let fail = true;
    vi.spyOn(api, "getConversation").mockImplementation(async (id) => {
      if (id === "backend-2" && fail) throw new Error("backend down");
      return detail(id);
    });
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { result } = await renderLoaded();

    act(() => {
      result.current.selectConversation("backend-2");
    });
    await waitFor(() => expect(result.current.activeConversation?.loadFailed).toBe(true));
    expect(result.current.activeConversation?.hydrated).toBe(false);

    fail = false;
    act(() => {
      result.current.selectConversation("backend-2");
    });
    await waitFor(() => expect(result.current.activeConversation?.messages).toHaveLength(2));
    expect(result.current.activeConversation?.hydrated).toBe(true);
    expect(result.current.activeConversation?.loadFailed).toBe(false);
  });

  it("does not send into a chat whose history cannot load, and keeps the question", async () => {
    vi.spyOn(api, "getConversation").mockImplementation(async (id) => {
      if (id === "backend-2") throw new Error("backend down");
      return detail(id);
    });
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const appendSpy = vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    const querySpy = vi.spyOn(api, "query");
    const { result } = await renderLoaded();

    act(() => {
      result.current.selectConversation("backend-2");
    });
    await waitFor(() => expect(result.current.activeConversation?.loadFailed).toBe(true));

    act(() => {
      result.current.setInput("Follow-up question");
    });
    await act(async () => {
      await result.current.sendMessage();
    });

    expect(querySpy).not.toHaveBeenCalled();
    expect(appendSpy).not.toHaveBeenCalled();
    expect(result.current.input).toBe("Follow-up question");
    expect(result.current.activeConversation?.messages).toHaveLength(0);
    expect(result.current.activeConversation?.loadFailed).toBe(true);
  });
});

describe("useChat thinking toggle (#291)", () => {
  beforeEach(() => {
    vi.spyOn(api, "listConversations").mockResolvedValue({ conversations: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("starts with thinking off and sends that with the question", async () => {
    controllableStream();
    const { result } = await sendQuestion();

    expect(result.current.thinking).toBe(false);
    expect(vi.mocked(api.queryStream).mock.calls[0][0]).toMatchObject({
      mode: "medium",
      thinking: false,
    });
  });

  it("sends thinking on once the user turns it on", async () => {
    controllableStream();
    vi.spyOn(api, "createConversation").mockResolvedValue(
      summary({ id: "chat-1", title: "New chat" }),
    );
    vi.spyOn(api, "appendMessage").mockResolvedValue(messageOut());
    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.conversations).toHaveLength(1));

    act(() => {
      result.current.setThinking(true);
      result.current.setInput("What does Robin build?");
    });
    act(() => {
      void result.current.sendMessage();
    });

    await waitFor(() => expect(api.queryStream).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.queryStream).mock.calls[0][0]).toMatchObject({
      thinking: true,
    });
  });
});
