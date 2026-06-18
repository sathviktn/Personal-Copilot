/**
 * Full-pane settings page.
 *
 * Rendered in the centre pane when the user clicks the gear icon in the
 * sidebar. Currently exposes ingestion tuning (chunk size and overlap);
 * future settings (theme, LLM model, embedding model) can be added as
 * additional sections without changing the page shell.
 *
 * Values are persisted to localStorage under the key
 * ``"copilot_settings"`` so they survive page reloads. The parent
 * (App.tsx) owns the in-memory state; this component calls ``onSave``
 * with the updated values and the parent flushes them to localStorage
 * and propagates them to IngestPanel.
 */
import { useState } from "react";
import { ArrowLeft, Settings } from "lucide-react";

/** The subset of app settings that this page exposes. */
export interface AppSettings {
  /** Token budget per chunk — sent to the backend with every ingest. */
  chunkSize: number;
  /** Token overlap between adjacent chunks. */
  chunkOverlap: number;
}

interface SettingsPageProps {
  /** Current persisted settings — used to pre-fill the form. */
  settings: AppSettings;
  /** Called when the user clicks Save. Parent persists + propagates. */
  onSave: (next: AppSettings) => void;
  /** Called when the user clicks Back. Parent switches view to "chat". */
  onClose: () => void;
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
}: {
  label: string;
  hint: string;
  value: string;
  onChange: (v: string) => void;
}) {
  function handleChange(e: React.ChangeEvent<HTMLInputElement>) {
    onChange(e.target.value);
  }

  return (
    <div className="space-y-1">
      <label className="block text-sm font-medium text-neutral-800">
        {label}
      </label>
      <p className="text-xs text-neutral-500">{hint}</p>
      <input
        type="number"
        value={value}
        onChange={handleChange}
        className="w-32 rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-neutral-500 focus:outline-none"
      />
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
export function SettingsPage({ settings, onSave, onClose }: SettingsPageProps) {
  const [draft, setDraft] = useState({
    chunkSize: String(settings.chunkSize),
    chunkOverlap: String(settings.chunkOverlap),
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
    };
    onSave(next);
    setDraft({
      chunkSize: String(next.chunkSize),
      chunkOverlap: String(next.chunkOverlap),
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
    draft.chunkSize !== String(settings.chunkSize) ||
    draft.chunkOverlap !== String(settings.chunkOverlap);

  return (
    <div className="flex h-full flex-col bg-white">
      {/* Header */}
      <div className="flex items-center gap-3 border-b border-neutral-200 px-6 py-4">
        <button
          type="button"
          onClick={onClose}
          className="flex items-center gap-1.5 rounded-md px-2 py-1 text-sm text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
        >
          <ArrowLeft size={16} />
          Back
        </button>
        <div className="flex items-center gap-2">
          <Settings size={18} className="text-neutral-500" />
          <h1 className="text-base font-semibold text-neutral-900">Settings</h1>
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto px-6 py-8">
        <div className="mx-auto max-w-lg space-y-10">

          {/* Ingestion section */}
          <section className="space-y-6">
            <div>
              <h2 className="text-sm font-semibold uppercase tracking-wide text-neutral-500">
                Ingestion
              </h2>
              <p className="mt-1 text-xs text-neutral-400">
                Changes apply on the next folder ingest — existing chunks in the
                database are not affected until you re-ingest.
              </p>
            </div>

            <div className="rounded-xl border border-neutral-200 bg-neutral-50 p-5 space-y-6">
              <NumberField
                label="Chunk size"
                hint="Token budget per chunk. Larger chunks preserve more context per retrieval hit but cost more LLM tokens. Recommended: 600–1200."
                value={draft.chunkSize}
                onChange={(v) => setDraft((d) => ({ ...d, chunkSize: v }))}
              />
              <NumberField
                label="Chunk overlap"
                hint="Tokens shared between adjacent chunks. Prevents sentences from being split at a boundary with no context. Recommended: 10–20% of chunk size."
                value={draft.chunkOverlap}
                onChange={(v) => setDraft((d) => ({ ...d, chunkOverlap: v }))}
              />
            </div>
          </section>

        </div>
      </div>

      {/* Footer */}
      <div className="border-t border-neutral-200 bg-white px-6 py-4">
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
