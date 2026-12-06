/**
 * App-settings hook: optional chunking overrides plus the light/dark theme.
 *
 * Settings are persisted to `localStorage` under `copilot_settings` and merged
 * over the defaults on load, so adding a new setting later never breaks a
 * previously-saved payload. The active theme is also mirrored onto
 * `document.documentElement.dataset.theme` so global CSS (scrollbars,
 * selection colour) can react without prop drilling.
 *
 * Chunk settings are *overrides* (#160): `null` means "use the server
 * default" (`CHUNK_SIZE` / `CHUNK_OVERLAP`, exposed by `GET /ingest/defaults`),
 * and a `null` value is never sent with an upload. The UI used to keep its own
 * defaults (800 / 150, labelled "tokens") that disagreed with the backend
 * (400 / 50 characters) and were sent with every chat upload. Payloads saved
 * before #160 carry no `version`; in those, the old defaults are read as
 * "unset" so they stop silently overriding the backend.
 */
import { useLayoutEffect, useState } from "react";
import type { AppSettings } from "../components/SettingsPage";
import { applyTheme, isDarkTheme } from "../theme";

/** `localStorage` key holding the serialised `AppSettings`. */
const SETTINGS_KEY = "copilot_settings";

/**
 * Payload version written with every save. Version 2 (#160) is the first
 * where chunk values are explicit user overrides rather than UI defaults.
 */
const SETTINGS_VERSION = 2;

/** The hard-coded UI defaults shipped before #160; never a user choice. */
const LEGACY_DEFAULTS = { chunkSize: 800, chunkOverlap: 150 } as const;

/** Defaults applied on first run or when stored settings are corrupt. */
const DEFAULT_SETTINGS: AppSettings = {
  chunkSize: null,
  chunkOverlap: null,
  theme: "light",
};

/** Accept a stored chunk value only if it is a usable positive integer. */
function storedChunkValue(value: unknown, legacyDefault: number, legacy: boolean): number | null {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) return null;
  // Pre-#160 payloads stored the UI default whether or not the user touched it.
  if (legacy && value === legacyDefault) return null;
  return value;
}

/** Load persisted settings, falling back to defaults on any parse failure. */
function loadSettings(): AppSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return DEFAULT_SETTINGS;
    const stored = JSON.parse(raw) as Record<string, unknown>;
    const legacy = stored.version !== SETTINGS_VERSION;
    return {
      chunkSize: storedChunkValue(stored.chunkSize, LEGACY_DEFAULTS.chunkSize, legacy),
      chunkOverlap: storedChunkValue(stored.chunkOverlap, LEGACY_DEFAULTS.chunkOverlap, legacy),
      theme: stored.theme === "dark" ? "dark" : "light",
    };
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

  // Mirror the theme onto <html data-theme="...">: the colour tokens in
  // index.css switch on it. A layout effect runs before the first paint, so a
  // dark-theme user never sees one frame of the light palette. applyTheme
  // holds colour transitions off for the switch, so all surfaces change
  // together (#239).
  useLayoutEffect(() => {
    applyTheme(document.documentElement, settings.theme);
  }, [settings.theme]);

  function saveSettings(next: AppSettings) {
    setSettings(next);
    // The version marker is what lets a later load tell a deliberate 800
    // apart from the pre-#160 default.
    localStorage.setItem(SETTINGS_KEY, JSON.stringify({ version: SETTINGS_VERSION, ...next }));
  }

  function toggleTheme() {
    saveSettings({
      ...settings,
      theme: dark ? "light" : "dark",
    });
  }

  return { settings, dark, saveSettings, toggleTheme };
}
