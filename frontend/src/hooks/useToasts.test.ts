/**
 * Tests for the transient toast stack.
 *
 * Fake timers make the 5-second auto-dismiss deterministic; `crypto.randomUUID`
 * is stubbed so toast ids are predictable (tests must not depend on random
 * data — see CLAUDE.md "Tests").
 */
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useToasts } from "./useToasts";

describe("useToasts", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    let n = 0;
    vi.spyOn(crypto, "randomUUID").mockImplementation(
      () => `00000000-0000-4000-8000-00000000000${++n}` as `${string}-${string}-${string}-${string}-${string}`,
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("starts empty", () => {
    const { result } = renderHook(() => useToasts());
    expect(result.current.toasts).toEqual([]);
  });

  it("pushes toasts in order with an 'info' default tone", () => {
    const { result } = renderHook(() => useToasts());

    act(() => {
      result.current.pushToast("first");
      result.current.pushToast("second", "error");
    });

    expect(result.current.toasts.map((t) => [t.message, t.tone])).toEqual([
      ["first", "info"],
      ["second", "error"],
    ]);
    // Distinct ids so React keys and dismiss() target the right toast.
    const [a, b] = result.current.toasts;
    expect(a.id).not.toBe(b.id);
  });

  it("auto-dismisses each toast after 5 seconds", () => {
    const { result } = renderHook(() => useToasts());

    act(() => result.current.pushToast("early"));
    act(() => vi.advanceTimersByTime(2_000));
    act(() => result.current.pushToast("late", "success"));

    act(() => vi.advanceTimersByTime(3_000));
    // Only the first toast has reached its 5 s lifetime.
    expect(result.current.toasts.map((t) => t.message)).toEqual(["late"]);

    act(() => vi.advanceTimersByTime(2_000));
    expect(result.current.toasts).toEqual([]);
  });

  it("dismisses a toast immediately and cancels its timer", () => {
    const { result } = renderHook(() => useToasts());

    act(() => {
      result.current.pushToast("keep");
      result.current.pushToast("close me");
    });
    const target = result.current.toasts[1];
    expect(vi.getTimerCount()).toBe(2);

    act(() => result.current.dismiss(target.id));

    expect(result.current.toasts.map((t) => t.message)).toEqual(["keep"]);
    // The dismissed toast's pending auto-dismiss timer was cleared.
    expect(vi.getTimerCount()).toBe(1);
  });

  it("treats dismissing an unknown id as a no-op", () => {
    const { result } = renderHook(() => useToasts());
    act(() => result.current.pushToast("stay"));

    act(() => result.current.dismiss("missing"));

    expect(result.current.toasts).toHaveLength(1);
  });
});
