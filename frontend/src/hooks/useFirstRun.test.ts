/**
 * When the first-run guide shows (#207). "First run" is derived from data
 * the shell already has: the knowledge summary and whether any chat has
 * messages. A dismissal, or a finished first run, is remembered in
 * `localStorage`.
 */
import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { KnowledgeSummary } from "../api/client";
import { FIRST_RUN_STORAGE_NAME, useFirstRun } from "./useFirstRun";
import type { FirstRunInput } from "./useFirstRun";

function summary(files: number): KnowledgeSummary {
  return {
    files,
    passages: files * 3,
    wiki: { state: "not_compiled", pages: 0, compiled_at: null },
  };
}

/** jsdom's storage is replaced so every test starts from a clean map. */
function installLocalStorageStub() {
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      clear: () => store.clear(),
      getItem: (name: string) => store.get(name) ?? null,
      removeItem: (name: string) => store.delete(name),
      setItem: (name: string, value: string) => store.set(name, value),
    },
  });
}

const LOADING: FirstRunInput = {
  knowledgeLoading: true,
  summary: null,
  knowledgeError: null,
  hasChats: false,
};
const EMPTY: FirstRunInput = { ...LOADING, knowledgeLoading: false, summary: summary(0) };

describe("useFirstRun", () => {
  beforeEach(() => installLocalStorageStub());

  it("stays hidden until the knowledge summary has loaded", () => {
    const { result } = renderHook(() => useFirstRun(LOADING));
    expect(result.current.visible).toBe(false);
  });

  it("shows for an empty knowledge base with no chats", () => {
    const { result } = renderHook(() => useFirstRun(EMPTY));
    expect(result.current.visible).toBe(true);
  });

  it("never shows for an existing user with indexed files", () => {
    const { result } = renderHook(() =>
      useFirstRun({ ...EMPTY, summary: summary(4) }),
    );
    expect(result.current.visible).toBe(false);
    expect(localStorage.getItem(FIRST_RUN_STORAGE_NAME)).toBe("true");
  });

  it("never shows for a user who already has chats", () => {
    const { result } = renderHook(() => useFirstRun({ ...EMPTY, hasChats: true }));
    expect(result.current.visible).toBe(false);
  });

  it("shows while the backend is unreachable so readiness can explain why", () => {
    const { result } = renderHook(() =>
      useFirstRun({ ...LOADING, knowledgeLoading: false, knowledgeError: "Failed to fetch" }),
    );
    expect(result.current.visible).toBe(true);
  });

  it("stays through indexing to the first question, then goes for good", () => {
    const { result, rerender } = renderHook((input: FirstRunInput) => useFirstRun(input), {
      initialProps: EMPTY,
    });
    // A source gets indexed: the guide moves to step 3 and the first run is
    // recorded, so a reload would not show it again.
    rerender({ ...EMPTY, summary: summary(1) });
    expect(result.current.visible).toBe(true);
    expect(localStorage.getItem(FIRST_RUN_STORAGE_NAME)).toBe("true");
    // The first question makes a chat: the transcript takes over.
    rerender({ ...EMPTY, summary: summary(1), hasChats: true });
    expect(result.current.visible).toBe(false);
  });

  it("remembers a dismissal", () => {
    const first = renderHook(() => useFirstRun(EMPTY));
    act(() => first.result.current.dismiss());
    expect(first.result.current.visible).toBe(false);
    expect(localStorage.getItem(FIRST_RUN_STORAGE_NAME)).toBe("true");

    const again = renderHook(() => useFirstRun(EMPTY));
    expect(again.result.current.visible).toBe(false);
  });

  it("treats a corrupt stored value as not dismissed", () => {
    localStorage.setItem(FIRST_RUN_STORAGE_NAME, "{oops");
    const { result } = renderHook(() => useFirstRun(EMPTY));
    expect(result.current.visible).toBe(true);
  });
});
