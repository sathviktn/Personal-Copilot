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
 */
import type { ThemeMode } from "./components/SettingsPage";

/** Return whether the selected theme uses the darker UI palette. */
export function isDarkTheme(theme: ThemeMode): boolean {
  return theme === "dark";
}
