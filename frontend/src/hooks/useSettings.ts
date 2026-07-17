/**
 * App-settings hook: chunking parameters plus the light/dark theme.
 *
 * Settings are persisted to `localStorage` under `copilot_settings` and merged
 * over the defaults on load, so adding a new setting later never breaks a
 * previously-saved payload. The active theme is also mirrored onto
 * `document.documentElement.dataset.theme` so global CSS (scrollbars,
 * selection colour) can react without prop drilling.
 */
import { useEffect, useState } from "react";
import type { AppSettings } from "../components/SettingsPage";
import { isDarkTheme } from "../theme";

/** `localStorage` key holding the serialised `AppSettings`. */
const SETTINGS_KEY = "copilot_settings";

/** Defaults applied on first run or when stored settings are corrupt. */
const DEFAULT_SETTINGS: AppSettings = {
  chunkSize: 800,
  chunkOverlap: 150,
  theme: "light",
};

/** Load persisted settings, falling back to defaults on any parse failure. */
function loadSettings(): AppSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (raw) return { ...DEFAULT_SETTINGS, ...JSON.parse(raw) };
  } catch {
    /* ignore corrupt localStorage */
  }
  return DEFAULT_SETTINGS;
}

/** Narrow interface returned by `useSettings`. */
export interface UseSettingsResult {
  /** Current settings snapshot. */
  settings: AppSettings;
  /** Convenience flag: whether the active theme is the dark palette. */
  dark: boolean;
  /** Persist a full settings object (state + `localStorage`). */
  saveSettings: (next: AppSettings) => void;
  /** Flip between light and dark, persisting the choice. */
  toggleTheme: () => void;
}

/**
 * Own settings state, persistence, and the document-level theme attribute.
 */
export function useSettings(): UseSettingsResult {
  const [settings, setSettings] = useState<AppSettings>(loadSettings);
  const dark = isDarkTheme(settings.theme);

  // Mirror the theme onto <html data-theme="..."> for global CSS hooks.
  useEffect(() => {
    document.documentElement.dataset.theme = settings.theme;
  }, [settings.theme]);

  function saveSettings(next: AppSettings) {
    setSettings(next);
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  }

  function toggleTheme() {
    saveSettings({
      ...settings,
      theme: dark ? "light" : "dark",
    });
  }

  return { settings, dark, saveSettings, toggleTheme };
}
