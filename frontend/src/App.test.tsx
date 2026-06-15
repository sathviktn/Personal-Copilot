/**
 * Regression tests for root-level conversation state.
 *
 * These tests exercise async UI flows that are easy to miss with typecheck-only
 * coverage: delayed backend responses must update the chat that initiated the
 * request, even if the user navigates elsewhere before the request settles.
 */
import "@testing-library/jest-dom/vitest";

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import { api } from "./api/client";
import type { QueryResponse } from "./api/client";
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
  });

  afterEach(() => {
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

    await user.click(screen.getByRole("button", { name: /who is sat/i }));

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
});
