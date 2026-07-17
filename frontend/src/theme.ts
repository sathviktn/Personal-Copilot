/**
 * Shared theme helpers for the app shell and presentational components.
 *
 * The theme is a two-value palette switch (`light` / `dark`) persisted in
 * settings (see `hooks/useSettings.ts`) and mirrored onto
 * `document.documentElement.dataset.theme`. Components receive the raw
 * `ThemeMode` and use `isDarkTheme` to branch their Tailwind class strings,
 * keeping the boolean check in one place instead of `theme === "dark"`
 * comparisons scattered across files.
 */
import type { ThemeMode } from "./components/SettingsPage";

/** Return whether the selected theme uses the darker UI palette. */
export function isDarkTheme(theme: ThemeMode): boolean {
  return theme === "dark";
}
