/**
 * Tests for `useArtifactPane`: when the right-hand Artifacts pane is open.
 *
 * The rule (#159): an empty chat keeps the pane collapsed, new artifacts
 * bring it back, switching chats re-derives it, and a manual toggle sticks
 * until one of those changes happens.
 */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useArtifactPane } from "./useArtifactPane";

/** Render the hook with props that tests can change via `rerender`. */
function setup(conversationId: string, artifactCount: number) {
  return renderHook(
    ({ id, count }: { id: string; count: number }) => useArtifactPane(id, count),
    { initialProps: { id: conversationId, count: artifactCount } },
  );
}

describe("useArtifactPane", () => {
  it("starts collapsed for a chat without artifacts", () => {
    const { result } = setup("c1", 0);
    expect(result.current.open).toBe(false);
  });

  it("starts open for a chat that already has artifacts", () => {
    const { result } = setup("c1", 2);
    expect(result.current.open).toBe(true);
  });

  it("opens when files are added to the current chat", () => {
    const { result, rerender } = setup("c1", 0);
    rerender({ id: "c1", count: 1 });
    expect(result.current.open).toBe(true);
  });

  it("re-derives the state when switching chats", () => {
    const { result, rerender } = setup("c1", 1);
    rerender({ id: "c2", count: 0 });
    expect(result.current.open).toBe(false);
    rerender({ id: "c1", count: 1 });
    expect(result.current.open).toBe(true);
  });

  it("keeps a manual toggle until the chat or its artifacts change", () => {
    const { result, rerender } = setup("c1", 1);

    act(() => result.current.setOpen(false));
    rerender({ id: "c1", count: 1 });
    expect(result.current.open).toBe(false);

    // A new upload in the same chat brings the pane back.
    rerender({ id: "c1", count: 2 });
    expect(result.current.open).toBe(true);

    act(() => result.current.setOpen(false));
    act(() => result.current.setOpen(true));
    expect(result.current.open).toBe(true);
  });
});
