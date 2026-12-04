/**
 * Tests for the pure conversation helpers in `conversationState.ts`.
 *
 * `conversationMessageCount` is the one rule for "how many messages does
 * this chat have?" (#188): an un-hydrated chat loaded from
 * `GET /conversations` has `messages: []` but a real `messageCount`, so
 * the server's count must win until the history is loaded.
 */
import { describe, expect, it } from "vitest";

import {
  conversationMessageCount,
  needsHydration,
} from "./conversationState";
import type { Conversation } from "./conversationState";

function chat(overrides: Partial<Conversation> = {}): Conversation {
  return { id: "c1", title: "Chat", messages: [], artifacts: [], ...overrides };
}

const twoMessages: Conversation["messages"] = [
  { id: "m1", role: "user", content: "hi" },
  { id: "m2", role: "assistant", content: "hello" },
];

describe("conversationMessageCount", () => {
  it("uses the server count while the chat is not hydrated", () => {
    expect(
      conversationMessageCount(chat({ backendId: "c1", hydrated: false, messageCount: 4 })),
    ).toBe(4);
  });

  it("treats a missing server count on an un-hydrated chat as zero", () => {
    expect(conversationMessageCount(chat({ backendId: "c1", hydrated: false }))).toBe(0);
  });

  it("uses the live messages once hydrated, even if the summary is stale", () => {
    expect(
      conversationMessageCount(
        chat({ backendId: "c1", hydrated: true, messageCount: 0, messages: twoMessages }),
      ),
    ).toBe(2);
  });

  it("uses the live messages for a local chat that was never persisted", () => {
    expect(conversationMessageCount(chat({ messages: twoMessages }))).toBe(2);
  });
});

describe("needsHydration", () => {
  it("is true for a persisted chat whose history is not loaded", () => {
    expect(needsHydration(chat({ backendId: "c1", hydrated: false }))).toBe(true);
  });

  it("is false once the history is loaded", () => {
    expect(needsHydration(chat({ backendId: "c1", hydrated: true }))).toBe(false);
  });

  it("is false for a local chat with no backend row", () => {
    expect(needsHydration(chat())).toBe(false);
  });
});
