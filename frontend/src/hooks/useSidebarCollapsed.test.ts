/**
 * Tests for `useSidebarCollapsed` (#186): the wide-screen sidebar rail.
 *
 * The rules under test:
 *
 * - The choice persists in `localStorage` (`copilot_sidebar_collapsed`), and a
 *   missing, corrupt or non-boolean stored value reads as "expanded".
 * - Collapsing only applies from Tailwind's `lg` breakpoint up. Below it the
 *   sidebar is the #159 drawer, which always shows in full, so `collapsed`
 *   is false there whatever was stored, and `collapsible` says so.
 * - Crossing the breakpoint re-evaluates without losing the stored choice.
 *
 * `window.matchMedia` is replaced by a controllable fake; jsdom has none.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useSidebarCollapsed } from "./useSidebarCollapsed";

const STORAGE_NAME = "copilot_sidebar_collapsed";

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

/** A fake `matchMedia` whose `matches` the test can flip at runtime. */
function installMatchMedia(initiallyWide: boolean) {
  let wide = initiallyWide;
  const listeners = new Set<() => void>();
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      get matches() {
        return wide;
      },
      media: query,
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    }),
  });
  return {
    /** Simulate a window resize across the breakpoint. */
    setWide(next: boolean) {
      wide = next;
      listeners.forEach((listener) => listener());
    },
  };
}

describe("useSidebarCollapsed", () => {
  beforeEach(() => {
    installLocalStorageStub();
  });

  afterEach(() => {
    // Drop the fake so other suites see jsdom's default (no matchMedia).
    Reflect.deleteProperty(window, "matchMedia");
    vi.restoreAllMocks();
  });

  it("starts expanded on a wide screen when nothing is stored", () => {
    installMatchMedia(true);
    const { result } = renderHook(() => useSidebarCollapsed());

    expect(result.current.collapsible).toBe(true);
    expect(result.current.collapsed).toBe(false);
  });

  it("restores a stored collapsed choice", () => {
    installMatchMedia(true);
    localStorage.setItem(STORAGE_NAME, "true");

    const { result } = renderHook(() => useSidebarCollapsed());

    expect(result.current.collapsed).toBe(true);
  });

  it.each(["{not json", '"yes"', "1", "{}"])(
    "reads a corrupt or non-boolean stored value (%s) as expanded",
    (raw) => {
      installMatchMedia(true);
      localStorage.setItem(STORAGE_NAME, raw);

      const { result } = renderHook(() => useSidebarCollapsed());

      expect(result.current.collapsed).toBe(false);
    },
  );

  it("toggles and persists the choice", () => {
    installMatchMedia(true);
    const { result } = renderHook(() => useSidebarCollapsed());

    act(() => result.current.toggle());
    expect(result.current.collapsed).toBe(true);
    expect(localStorage.getItem(STORAGE_NAME)).toBe("true");

    act(() => result.current.toggle());
    expect(result.current.collapsed).toBe(false);
    expect(localStorage.getItem(STORAGE_NAME)).toBe("false");
  });

  it("never collapses below lg, whatever was stored", () => {
    installMatchMedia(false);
    localStorage.setItem(STORAGE_NAME, "true");

    const { result } = renderHook(() => useSidebarCollapsed());

    expect(result.current.collapsible).toBe(false);
    expect(result.current.collapsed).toBe(false);
  });

  it("follows the viewport across the breakpoint and keeps the choice", () => {
    const media = installMatchMedia(true);
    localStorage.setItem(STORAGE_NAME, "true");
    const { result } = renderHook(() => useSidebarCollapsed());
    expect(result.current.collapsed).toBe(true);

    act(() => media.setWide(false));
    expect(result.current.collapsed).toBe(false);
    expect(result.current.collapsible).toBe(false);

    act(() => media.setWide(true));
    expect(result.current.collapsed).toBe(true);
  });

  it("treats an environment without matchMedia as narrow", () => {
    Reflect.deleteProperty(window, "matchMedia");
    localStorage.setItem(STORAGE_NAME, "true");

    const { result } = renderHook(() => useSidebarCollapsed());

    expect(result.current.collapsible).toBe(false);
    expect(result.current.collapsed).toBe(false);
  });

  it("still toggles when storage refuses the write", () => {
    installMatchMedia(true);
    vi.spyOn(localStorage, "setItem").mockImplementation(() => {
      throw new Error("quota exceeded");
    });
    const { result } = renderHook(() => useSidebarCollapsed());

    act(() => result.current.toggle());

    expect(result.current.collapsed).toBe(true);
  });
});
