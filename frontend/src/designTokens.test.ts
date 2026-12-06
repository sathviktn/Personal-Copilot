/**
 * Guards the design tokens in `index.css` (design pass, "Index" direction).
 *
 * Parses the light palette from the `@theme` block and the dark palette from
 * `html[data-theme="dark"]`, then checks WCAG 2.x contrast for every pair the
 * UI actually draws: body and muted text and accent-coloured text on each
 * surface, the label on an accent button, and status text on its soft fill.
 * A palette tweak that drops any pair below AA (4.5:1) fails here instead of
 * in a screenshot. It also checks both themes define the same token names, so
 * no utility silently falls back to the light value in dark mode.
 */
import { describe, expect, it } from "vitest";

import css from "./index.css?raw";

/** `--color-*` declarations inside the first block that starts at `marker`. */
function palette(marker: string): Record<string, string> {
  const start = css.indexOf(marker);
  const body = css.slice(start, css.indexOf("}", css.indexOf("{", start)));
  const out: Record<string, string> = {};
  for (const match of body.matchAll(/--color-([a-z-]+):\s*(#[0-9a-f]{6})/g)) out[match[1]] = match[2];
  return out;
}

/** Relative luminance of a `#rrggbb` colour (WCAG 2.x). */
function luminance(hex: string): number {
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r, g, b] = channels.map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio between two colours. */
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const THEMES = { light: palette("@theme {"), dark: palette('html[data-theme="dark"] {') };

/** [foreground, background] token pairs the components draw. */
const PAIRS: [string, string][] = [
  ...["surface", "surface-raised", "surface-sunken", "surface-hover"].flatMap((bg): [string, string][] => [
    ["text", bg],
    ["text-muted", bg],
    ["accent-text", bg],
  ]),
  ["danger", "surface-raised"],
  ["success", "surface-raised"],
  ["warning", "surface-raised"],
  ["accent-contrast", "accent"],
  ["accent-contrast", "accent-hover"],
  ["accent-text", "accent-soft"],
  ["danger", "danger-soft"],
  ["success", "success-soft"],
  ["warning", "warning-soft"],
  ["text", "accent-soft"],
];

describe("design tokens", () => {
  it("defines the same colour tokens in both themes", () => {
    expect(Object.keys(THEMES.dark).sort()).toEqual(Object.keys(THEMES.light).sort());
    expect(Object.keys(THEMES.light).length).toBeGreaterThan(15);
  });

  for (const [theme, colours] of Object.entries(THEMES)) {
    it.each(PAIRS)(`${theme}: %s on %s meets WCAG AA`, (fg, bg) => {
      expect(colours[fg], fg).toBeDefined();
      expect(colours[bg], bg).toBeDefined();
      expect(contrast(colours[fg], colours[bg])).toBeGreaterThanOrEqual(4.5);
    });
  }

  it("keeps the accent visible as a non-text indicator (3:1) on every surface", () => {
    for (const colours of Object.values(THEMES)) {
      for (const bg of ["surface", "surface-raised", "surface-sunken"]) {
        expect(contrast(colours.accent, colours[bg])).toBeGreaterThanOrEqual(3);
      }
    }
  });
});
