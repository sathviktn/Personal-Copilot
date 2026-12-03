/**
 * Full-pane settings page.
 *
 * Rendered in the centre pane when the user clicks the gear icon in the
 * sidebar. Exposes ingestion tuning (chunk size and overlap), the theme,
 * and an Integrations section holding the Gmail card (#82). Future
 * settings (LLM model, embedding model) can be added as additional
 * sections without changing the page shell.
 *
 * The Gmail card acts immediately (connect, sync, disconnect) rather than
 * through the Save button: those are server-side actions, not local
 * preferences, so they never mark the form dirty.
 *
 * Values are persisted to localStorage under the key
 * ``"copilot_settings"`` so they survive page reloads. The parent
 * (App.tsx) owns the in-memory state; this component calls ``onSave``
 * with the updated values and the parent flushes them to localStorage
 * and propagates them to IngestPanel.
 */
import { useState } from "react";
import { ArrowLeft, Moon, Settings, Sun } from "lucide-react";
import type { GmailToast } from "../hooks/useGmail";
import { GmailCard } from "./GmailCard";

/** Supported UI theme modes. */
export type ThemeMode = "light" | "dark";

/** The subset of app settings that this page exposes. */
export interface AppSettings {
  /** Token budget per chunk — sent to the backend with every ingest. */
  chunkSize: number;
  /** Token overlap between adjacent chunks. */
  chunkOverlap: number;
  /** Persisted app chrome theme. */
  theme: ThemeMode;
}

interface SettingsPageProps {
  /** Current persisted settings — used to pre-fill the form. */
  settings: AppSettings;
  /** Called when the user clicks Save. Parent persists + propagates. */
  onSave: (next: AppSettings) => void;
  /** Called when the user clicks Back. Parent switches view to "chat". */
  onClose: () => void;
  /** Shell toast callback, used by the Gmail card to report outcomes. */
  onToast: GmailToast;
}

/**
 * Controlled number input that keeps the field editable as a string while
 * the user is typing. SettingsPage performs validation when Save commits.
 */
function NumberField({
  label,
  hint,
  value,
  onChange,
  dark = false,
}: {
  label: string;
  hint: string;
  value: string;
  onChange: (v: string) => void;
  dark?: boolean;
}) {
  function handleChange(e: React.ChangeEvent<HTMLInputElement>) {
    onChange(e.target.value);
  }

  return (
    <div className="space-y-1">
      <label className={dark ? "block text-sm font-medium text-neutral-100" : "block text-sm font-medium text-neutral-800"}>
        {label}
      </label>
      <p className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>{hint}</p>
      <input
        type="number"
        value={value}
        onChange={handleChange}
        className={
          dark
            ? "w-32 rounded-lg border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-500 focus:outline-none"
            : "w-32 rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-neutral-500 focus:outline-none"
        }
      />
    </div>
  );
}

/** Two-option theme switch used by the settings page. */
function ThemeField({
  value,
  onChange,
  dark = false,
}: {
  value: ThemeMode;
  onChange: (value: ThemeMode) => void;
  dark?: boolean;
}) {
  return (
    <div className="space-y-3">
      <div>
        <label className={dark ? "block text-sm font-medium text-neutral-100" : "block text-sm font-medium text-neutral-800"}>
          Theme
        </label>
        <p className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>
          Choose the UI theme used across the chat, sidebar, and settings pages.
        </p>
      </div>
      <div className={dark ? "inline-flex rounded-lg border border-neutral-700 bg-neutral-950 p-1" : "inline-flex rounded-lg border border-neutral-300 bg-white p-1"}>
        <button
          type="button"
          onClick={() => onChange("light")}
          className={
            value === "light"
              ? "flex items-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white"
              : dark
                ? "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-300 hover:bg-neutral-800"
                : "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-700 hover:bg-neutral-100"
          }
        >
          <Sun size={16} />
          Light
        </button>
        <button
          type="button"
          onClick={() => onChange("dark")}
          className={
            value === "dark"
              ? "flex items-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white"
              : dark
                ? "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-300 hover:bg-neutral-800"
                : "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-700 hover:bg-neutral-100"
          }
        >
          <Moon size={16} />
          Dark
        </button>
      </div>
    </div>
  );
}

/** Clamp a string-backed numeric setting into the allowed backend range. */
function parseBoundedNumber(raw: string, fallback: number, min: number, max: number) {
  const parsed = parseInt(raw, 10);
  const value = Number.isNaN(parsed) ? fallback : parsed;
  return Math.max(min, Math.min(max, value));
}

/** Settings page shell with section layout and Save / Back controls. */
export function SettingsPage({ settings, onSave, onClose, onToast }: SettingsPageProps) {
  const dark = settings.theme === "dark";
  const [draft, setDraft] = useState({
    chunkSize: String(settings.chunkSize),
    chunkOverlap: String(settings.chunkOverlap),
    theme: settings.theme,
  });
  const [saved, setSaved] = useState(false);

  function handleSave() {
    const chunkSizeVal = parseBoundedNumber(
      draft.chunkSize,
      settings.chunkSize,
      100,
      4000,
    );
    const chunkOverlapVal = parseBoundedNumber(
      draft.chunkOverlap,
      settings.chunkOverlap,
      0,
      Math.min(1000, chunkSizeVal - 10),
    );
    const next = {
      chunkSize: chunkSizeVal,
      chunkOverlap: chunkOverlapVal,
      theme: draft.theme,
    };
    onSave(next);
    setDraft({
      chunkSize: String(next.chunkSize),
      chunkOverlap: String(next.chunkOverlap),
      theme: next.theme,
    });
    setSaved(true);
    setTimeout(() => setSaved(false), 2000);
  }

  const normalizedDraft = {
    chunkSize: parseBoundedNumber(draft.chunkSize, settings.chunkSize, 100, 4000),
    chunkOverlap: parseBoundedNumber(
      draft.chunkOverlap,
      settings.chunkOverlap,
      0,
      Math.min(
        1000,
        parseBoundedNumber(draft.chunkSize, settings.chunkSize, 100, 4000) - 10,
      ),
    ),
  };
  const dirty =
    normalizedDraft.chunkSize !== settings.chunkSize ||
    normalizedDraft.chunkOverlap !== settings.chunkOverlap ||
    draft.theme !== settings.theme ||
    draft.chunkSize !== String(settings.chunkSize) ||
    draft.chunkOverlap !== String(settings.chunkOverlap);

  return (
    <div className={dark ? "flex h-full flex-col bg-neutral-950" : "flex h-full flex-col bg-white"}>
      {/* Header */}
      <div className={dark ? "flex items-center gap-3 border-b border-neutral-800 px-6 py-4" : "flex items-center gap-3 border-b border-neutral-200 px-6 py-4"}>
        <button
          type="button"
          onClick={onClose}
          className={
            dark
              ? "flex items-center gap-1.5 rounded-md px-2 py-1 text-sm text-neutral-300 hover:bg-neutral-800 hover:text-neutral-100"
              : "flex items-center gap-1.5 rounded-md px-2 py-1 text-sm text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
          }
        >
          <ArrowLeft size={16} />
          Back
        </button>
        <div className="flex items-center gap-2">
          <Settings size={18} className={dark ? "text-neutral-400" : "text-neutral-500"} />
          <h1 className={dark ? "text-base font-semibold text-neutral-100" : "text-base font-semibold text-neutral-900"}>Settings</h1>
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto px-6 py-8">
        <div className="mx-auto max-w-lg space-y-10">

          {/* Ingestion section */}
          <section className="space-y-6">
            <div>
              <h2 className={dark ? "text-sm font-semibold uppercase tracking-wide text-neutral-400" : "text-sm font-semibold uppercase tracking-wide text-neutral-500"}>
                Ingestion
              </h2>
              <p className={dark ? "mt-1 text-xs text-neutral-500" : "mt-1 text-xs text-neutral-400"}>
                Changes apply on the next folder ingest — existing chunks in the
                database are not affected until you re-ingest.
              </p>
            </div>

            <div className={dark ? "rounded-xl border border-neutral-800 bg-neutral-900 p-5 space-y-6" : "rounded-xl border border-neutral-200 bg-neutral-50 p-5 space-y-6"}>
              <ThemeField
                value={draft.theme}
                dark={dark}
                onChange={(value) => setDraft((d) => ({ ...d, theme: value }))}
              />
              <NumberField
                label="Chunk size"
                hint="Token budget per chunk. Larger chunks preserve more context per retrieval hit but cost more LLM tokens. Recommended: 600–1200."
                value={draft.chunkSize}
                dark={dark}
                onChange={(v) => setDraft((d) => ({ ...d, chunkSize: v }))}
              />
              <NumberField
                label="Chunk overlap"
                hint="Tokens shared between adjacent chunks. Prevents sentences from being split at a boundary with no context. Recommended: 10–20% of chunk size."
                value={draft.chunkOverlap}
                dark={dark}
                onChange={(v) => setDraft((d) => ({ ...d, chunkOverlap: v }))}
              />
            </div>
          </section>

          {/* Integrations section (#82): acts immediately, not via Save. */}
          <section className="space-y-6">
            <div>
              <h2 className={dark ? "text-sm font-semibold uppercase tracking-wide text-neutral-400" : "text-sm font-semibold uppercase tracking-wide text-neutral-500"}>
                Integrations
              </h2>
              <p className={dark ? "mt-1 text-xs text-neutral-500" : "mt-1 text-xs text-neutral-400"}>
                Actions here apply right away.
              </p>
            </div>
            <GmailCard dark={dark} onToast={onToast} />
          </section>

        </div>
      </div>

      {/* Footer */}
      <div className={dark ? "border-t border-neutral-800 bg-neutral-950 px-6 py-4" : "border-t border-neutral-200 bg-white px-6 py-4"}>
        <div className="mx-auto flex max-w-lg items-center gap-3">
          <button
            type="button"
            onClick={handleSave}
            disabled={!dirty}
            className="rounded-lg bg-neutral-900 px-5 py-2 text-sm font-medium text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Save
          </button>
          {saved && (
            <span className="text-sm text-emerald-600">Saved</span>
          )}
          {!saved && dirty && (
            <span className="text-xs text-neutral-400">Unsaved changes</span>
          )}
        </div>
      </div>
    </div>
  );
}
