/**
 * Tests for `applyTheme` (#239): a theme switch changes every surface in the
 * same frame.
 *
 * Cause of #239: elements with `transition-colors` turned the token change
 * into a CSS transition, and a transition only starts on the next rendered
 * frame. In a throttled page (a hidden or background browser pane renders a
 * frame every few hundred ms) those elements kept the old theme's colour
 * until then, while untransitioned surfaces had already switched. The fix
 * switches transitions off for the one style pass in which `data-theme`
 * changes, so no transition is created at all.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import css from "./index.css?raw";
import { applyTheme, THEME_SWITCHING_ATTR } from "./theme";

describe("applyTheme", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    delete document.documentElement.dataset.theme;
    document.documentElement.removeAttribute(THEME_SWITCHING_ATTR);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("sets data-theme on the root", () => {
    applyTheme(document.documentElement, "dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("flushes styles with transitions off and the new theme already set", () => {
    const root = document.documentElement;
    const seen: Array<{ theme: string | undefined; switching: boolean }> = [];
    vi.spyOn(window, "getComputedStyle").mockImplementation(() => {
      seen.push({ theme: root.dataset.theme, switching: root.hasAttribute(THEME_SWITCHING_ATTR) });
      return { color: "" } as CSSStyleDeclaration;
    });

    applyTheme(root, "dark");

    // The forced style pass is what makes the new colours land without a
    // transition: it must see both the new theme and transitions disabled.
    expect(seen).toContainEqual({ theme: "dark", switching: true });
  });

  it("turns transitions back on afterwards, so hover and focus still animate", () => {
    const root = document.documentElement;
    applyTheme(root, "dark");
    vi.runAllTimers();
    expect(root.hasAttribute(THEME_SWITCHING_ATTR)).toBe(false);
  });

  it("keeps transitions off while switches come in quick succession", () => {
    const root = document.documentElement;
    applyTheme(root, "dark");
    applyTheme(root, "light");
    vi.runAllTimers();
    expect(root.dataset.theme).toBe("light");
    expect(root.hasAttribute(THEME_SWITCHING_ATTR)).toBe(false);
  });
});

describe("index.css theme-switch rule", () => {
  it("disables transitions on every element while the root is switching", () => {
    // One rule, keyed on the attribute applyTheme sets, covering pseudo-elements too.
    const rule = /html\[data-theme-switching\][^{]*\*[^{]*\{[^}]*transition:\s*none\s*!important/;
    expect(css).toMatch(rule);
  });
});
