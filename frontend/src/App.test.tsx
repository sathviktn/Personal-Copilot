/**
 * Regression tests for root-level conversation state.
 *
 * These tests exercise async UI flows that are easy to miss with typecheck-only
 * coverage: delayed backend responses must update the chat that initiated the
 * request, even if the user navigates elsewhere before the request settles.
 */
import "@testing-library/jest-dom/vitest";

import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import { api, remindersApi } from "./api/client";
import type { QueryResponse, Reminder } from "./api/client";
import { applyConversationUpdate } from "./conversationState";

function installLocalStorageStub() {
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      clear: () => store.clear(),
      getItem: (key: string) => store.get(key) ?? null,
      removeItem: (key: string) => store.delete(key),
      setItem: (key: string, value: string) => store.set(key, value),
    },
  });
}

describe("App conversation async updates", () => {
  beforeEach(() => {
    installLocalStorageStub();
    localStorage.clear();
    vi.spyOn(api, "health").mockResolvedValue({
      status: "ok",
      version: "test",
      ollama: true,
      db: true,
    });
    // Conversation persistence is exercised in useChat.test.ts; here it
    // just needs to not hit the network.
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [],
    });
    vi.spyOn(api, "createConversation").mockResolvedValue({
      id: "backend-test-id",
      title: "New chat",
      updated_at: "2026-07-20T00:00:00Z",
      message_count: 0,
    });
    // The Upcoming panel's hook polls from the shell; empty by default.
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [],
    });
    vi.spyOn(api, "appendMessage").mockResolvedValue({
      id: "msg-test-id",
      role: "user",
      content: "",
      sources: [],
      created_at: "2026-07-20T00:00:00Z",
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("keeps delayed query responses in the conversation that sent them", async () => {
    let resolveQuery: (response: QueryResponse) => void = () => undefined;
    vi.spyOn(api, "query").mockImplementation(
      () =>
        new Promise<QueryResponse>((resolve) => {
          resolveQuery = resolve;
        }),
    );

    render(<App />);

    const user = userEvent.setup();
    await user.type(
      screen.getByPlaceholderText(
        "Ask a question. Enter sends, Shift+Enter adds a line.",
      ),
      "Who is Sat?",
    );
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(api.query).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: /new chat/i }));

    await act(async () => {
      resolveQuery({
        answer: "Sat is an AI engineer.",
        sources: [],
      });
    });

    await waitFor(() =>
      expect(screen.queryByText("...")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Sat is an AI engineer.")).not.toBeInTheDocument();

    // ^ anchor: the row's delete button is also named "…Who is Sat?".
    await user.click(screen.getByRole("button", { name: /^who is sat/i }));

    const transcript = screen.getByText("Sat is an AI engineer.").closest("main");
    expect(transcript).not.toBeNull();
    expect(
      within(transcript as HTMLElement).getAllByText("Who is Sat?"),
    ).toHaveLength(2);
  });

  it("applies conversation updates to an explicit target conversation", () => {
    const next = applyConversationUpdate(
      [
        { id: "active", title: "Active", messages: [], artifacts: [] },
        { id: "target", title: "Target", messages: [], artifacts: [] },
      ],
      "active",
      (conversation) => ({ ...conversation, title: "Updated target" }),
      "target",
    );

    expect(next).toEqual([
      { id: "active", title: "Active", messages: [], artifacts: [] },
      { id: "target", title: "Updated target", messages: [], artifacts: [] },
    ]);
  });

  it("does not create another blank chat when the current chat is still empty", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);

    const user = userEvent.setup();
    expect(screen.getAllByRole("button", { name: /^new chat/i })).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: /^new chat$/i }));

    expect(screen.getAllByRole("button", { name: /^new chat/i })).toHaveLength(2);
  });

  it("shows a single ingest control that opens folder, file, and drive actions", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);
    const user = userEvent.setup();

    expect(screen.getAllByRole("button", { name: /ingest into this chat/i })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: /ingest into this chat/i }));
    expect(screen.getByRole("button", { name: /upload folder/i })).toBeVisible();
    expect(screen.getByRole("button", { name: /upload files/i })).toBeVisible();
    expect(screen.queryByRole("button", { name: /open google drive/i })).not.toBeInTheDocument();
  });

  it("hides google drive actions in a new chat while the feature is gated off", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);
    const user = userEvent.setup();

    expect(
      screen.getByText("Ask anything about your documents"),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^upload$/i }));
    expect(screen.getByRole("button", { name: /upload folder/i })).toBeVisible();
    expect(screen.getByRole("button", { name: /upload files/i })).toBeVisible();
    expect(screen.queryByRole("button", { name: /upload google drive/i })).not.toBeInTheDocument();
  });

  it("toggles theme and persists the selection", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);
    const user = userEvent.setup();

    expect(screen.getByRole("button", { name: /switch to dark theme/i })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /switch to dark theme/i }));

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem("copilot_settings")).toContain('"theme":"dark"');
    expect(screen.getByRole("button", { name: /switch to light theme/i })).toBeInTheDocument();
  });

  it("opens the Upcoming panel from the sidebar and closes back to chat", async () => {
    const due: Reminder = {
      id: "r1",
      fact_id: "f1",
      title: "Southbank Energy: AUD 184.20 due 18 Dec 2026",
      state: "due",
      due_date: "2026-12-18",
      remind_at: "2026-12-16T22:00:00Z",
      snooze_until: null,
      overdue: false,
      is_autopay: true,
      payee: "Southbank Energy",
      amount: "184.20",
      currency: "AUD",
      confidence: "high",
      evidence: "Your bill of $184.20 is due on 18 December 2026.",
      sender: "billing@southbank.example",
      subject: "Your December bill",
      received_at: "2026-12-01T03:15:00Z",
      gmail_message_id: "18c0ffee",
      gmail_thread_id: "18c0ffee",
      created_at: "2026-12-01T03:20:00Z",
      updated_at: "2026-12-01T03:20:00Z",
    };
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [due],
    });

    render(<App />);
    const user = userEvent.setup();

    // The hook loads from the shell, so the badge is there before opening.
    await user.click(
      await screen.findByRole("button", { name: "Upcoming, 1 need attention" }),
    );

    expect(screen.getByRole("heading", { name: "Due (1)" })).toBeVisible();
    expect(screen.getByText("Southbank Energy")).toBeVisible();
    expect(screen.getByText("autopay")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Close upcoming" }));
    expect(
      screen.getByText("Ask anything about your documents"),
    ).toBeInTheDocument();
  });
});
