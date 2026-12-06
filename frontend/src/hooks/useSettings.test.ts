/**
 * Tests for `useSettings` (#160): chunk settings are *overrides*.
 *
 * `null` means "use the server default" (`GET /ingest/defaults`), so a value
 * the user never changed is never sent and can't drift from `CHUNK_SIZE`.
 * Payloads saved before #160 carried the old hard-coded UI defaults
 * (800 / 150 "tokens"); those are read as "unset", not as a user choice.
 */
import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { THEME_SWITCHING_ATTR } from "../theme";
import { useSettings } from "./useSettings";

const KEY = "copilot_settings";

/** jsdom's storage is replaced so every test starts from a clean map. */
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

describe("useSettings", () => {
  beforeEach(() => {
    installLocalStorageStub();
  });

  it("starts with no chunk overrides so the server default applies", () => {
    const { result } = renderHook(() => useSettings());

    expect(result.current.settings).toEqual({
      chunkSize: null,
      chunkOverlap: null,
      theme: "light",
    });
  });

  it("treats the pre-#160 defaults (800 / 150) as unset, keeping the theme", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ chunkSize: 800, chunkOverlap: 150, theme: "dark" }),
    );

    const { result } = renderHook(() => useSettings());

    expect(result.current.settings).toEqual({
      chunkSize: null,
      chunkOverlap: null,
      theme: "dark",
    });
  });

  it("keeps a legacy value the user had actually customised", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ chunkSize: 1000, chunkOverlap: 150, theme: "light" }),
    );

    const { result } = renderHook(() => useSettings());

    expect(result.current.settings.chunkSize).toBe(1000);
    expect(result.current.settings.chunkOverlap).toBeNull();
  });

  it("keeps 800 / 150 when saved by the current version on purpose", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ version: 2, chunkSize: 800, chunkOverlap: 150, theme: "light" }),
    );

    const { result } = renderHook(() => useSettings());

    expect(result.current.settings.chunkSize).toBe(800);
    expect(result.current.settings.chunkOverlap).toBe(150);
  });

  it("ignores non-numeric stored chunk values", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ version: 2, chunkSize: "big", chunkOverlap: -5, theme: "light" }),
    );

    const { result } = renderHook(() => useSettings());

    expect(result.current.settings.chunkSize).toBeNull();
    expect(result.current.settings.chunkOverlap).toBeNull();
  });

  it("persists saved settings with the version marker", () => {
    const { result } = renderHook(() => useSettings());

    act(() =>
      result.current.saveSettings({ chunkSize: 600, chunkOverlap: null, theme: "dark" }),
    );

    expect(result.current.settings.chunkSize).toBe(600);
    expect(JSON.parse(localStorage.getItem(KEY) ?? "{}")).toEqual({
      version: 2,
      chunkSize: 600,
      chunkOverlap: null,
      theme: "dark",
    });
  });

  it("switches the theme with colour transitions held off for that frame (#239)", () => {
    const root = document.documentElement;
    const { result } = renderHook(() => useSettings());
    const seen: boolean[] = [];
    const spy = vi.spyOn(window, "getComputedStyle").mockImplementation(() => {
      if (root.dataset.theme === "dark") seen.push(root.hasAttribute(THEME_SWITCHING_ATTR));
      return { color: "" } as CSSStyleDeclaration;
    });

    act(() => result.current.toggleTheme());

    expect(root.dataset.theme).toBe("dark");
    expect(seen).toContain(true);
    spy.mockRestore();
  });
});
