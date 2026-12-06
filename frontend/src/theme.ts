/**
 * Shared theme helpers for the app shell and presentational components.
 *
 * The theme is a two-value palette switch (`light` / `dark`) persisted in
 * settings (see `hooks/useSettings.ts`) and mirrored onto
 * `document.documentElement.dataset.theme`. Colours do not branch on it:
 * the semantic tokens in `index.css` switch palette on that attribute, so
 * components write one class for both themes. `isDarkTheme` remains for the
 * few non-colour choices (the Sun/Moon icon of a theme toggle), keeping the
 * check in one place instead of `theme === "dark"` comparisons.
 *
 * `applyTheme` sets that attribute without colour transitions (#239). Every
 * `transition-colors` element would otherwise turn the token change into a
 * CSS transition, and a transition only starts on the next rendered frame.
 * In a throttled page (a hidden or background tab renders a frame every few
 * hundred ms) those elements kept the old theme's colour until then, beside
 * surfaces that had already switched. Matching rule: `index.css`.
 */
import type { ThemeMode } from "./components/SettingsPage";

/** Root attribute that switches off every transition while it is present. */
export const THEME_SWITCHING_ATTR = "data-theme-switching";

/** Pending re-enable, so quick repeated switches share one window. */
let reenableTimer: ReturnType<typeof setTimeout> | undefined;

/** Return whether the selected theme uses the darker UI palette. */
export function isDarkTheme(theme: ThemeMode): boolean {
  return theme === "dark";
}

/**
 * Apply `theme` to `root` so every surface changes in the same frame.
 *
 * Transitions are switched off, the attribute set, and a style pass forced
 * while they are off: that pass computes the new colours with no transition,
 * so there is nothing left to animate when transitions come back on a task
 * later. Hover and focus transitions are unaffected outside that window.
 */
export function applyTheme(root: HTMLElement, theme: ThemeMode): void {
  root.setAttribute(THEME_SWITCHING_ATTR, "");
  root.dataset.theme = theme;
  // Reading a computed value forces the style recalc now, not at the next frame.
  void window.getComputedStyle(root).color;
  clearTimeout(reenableTimer);
  reenableTimer = setTimeout(() => root.removeAttribute(THEME_SWITCHING_ATTR), 0);
}
