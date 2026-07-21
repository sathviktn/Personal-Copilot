/**
 * Tests for conversation persistence in `useChat`.
 *
 * Chats must survive a refresh: existing conversations load from the
 * backend on mount, a chat's full history hydrates lazily on first
 * selection, and every sent message mirrors to Postgres via
 * `POST /conversations/{id}/messages` (lazily creating the backend row
 * on a chat's first message).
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
      result.current.setInput("What is Sat building?");
    });
    await act(async () => {
      await result.current.sendMessage();
    });

    expect(api.createConversation).toHaveBeenCalledTimes(1);
    expect(api.appendMessage).toHaveBeenCalledWith("new-backend-id", {
      role: "user",
      content: "What is Sat building?",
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
