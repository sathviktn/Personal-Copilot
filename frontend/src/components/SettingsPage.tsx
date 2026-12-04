/**
 * Full-pane settings page.
 *
 * Rendered in the centre pane when the user clicks the gear icon in the
 * sidebar. Sections: Appearance (theme), Ingestion (chunk size and overlap)
 * and Integrations, holding the Gmail card (#82). Future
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
 *
 * Chunk settings (#160) are in **characters** and are optional overrides:
 * a blank field is stored as `null` and never sent, so the backend's own
 * `CHUNK_SIZE` / `CHUNK_OVERLAP` apply. Those defaults are read from
 * `GET /ingest/defaults` (shown as the placeholder), never duplicated here.
 * A typed value equal to the server default is also stored as `null`, so it
 * keeps following the server if `CHUNK_SIZE` changes. The overrides apply
 * only to files added in a chat (`POST /ingest/upload`); folders added under
 * Sources and the watcher always use the server defaults, and the copy says so.
 */
import { useId, useState } from "react";
import { ArrowLeft, Moon, Settings, Sun } from "lucide-react";
import type { GmailToast } from "../hooks/useGmail";
import { useIngestDefaults } from "../hooks/useIngestDefaults";
import type { ChunkDefaults } from "../hooks/useIngestDefaults";
import { GmailCard } from "./GmailCard";

/** Supported UI theme modes. */
export type ThemeMode = "light" | "dark";

/** The subset of app settings that this page exposes. */
export interface AppSettings {
  /**
   * Characters per chunk for chat uploads, or `null` to use the server
   * default (`CHUNK_SIZE`). `null` is never sent with an upload.
   */
  chunkSize: number | null;
  /** Characters shared by adjacent chunks, or `null` for `CHUNK_OVERLAP`. */
  chunkOverlap: number | null;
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
  placeholder,
  onChange,
  dark = false,
}: {
  label: string;
  hint: string;
  value: string;
  /** Shown while the field is blank, i.e. while the server default applies. */
  placeholder: string;
  onChange: (v: string) => void;
  dark?: boolean;
}) {
  const inputId = useId();
  const hintId = useId();

  function handleChange(e: React.ChangeEvent<HTMLInputElement>) {
    onChange(e.target.value);
  }

  return (
    <div className="space-y-1">
      <label htmlFor={inputId} className={dark ? "block text-sm font-medium text-neutral-100" : "block text-sm font-medium text-neutral-800"}>
        {label}
      </label>
      <p id={hintId} className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>{hint}</p>
      <input
        id={inputId}
        type="number"
        value={value}
        placeholder={placeholder}
        aria-describedby={hintId}
        onChange={handleChange}
        className={
          dark
            ? "w-40 rounded-lg border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 placeholder:text-neutral-500 focus:border-neutral-500 focus:outline-none"
            : "w-40 rounded-lg border border-neutral-300 px-3 py-2 text-sm placeholder:text-neutral-400 focus:border-neutral-500 focus:outline-none"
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

/** Chunk-size bounds the form accepts (characters). */
const CHUNK_SIZE_MIN = 100;
const CHUNK_SIZE_MAX = 4000;
/** Upper bound for overlap, and the gap it must keep below the chunk size. */
const CHUNK_OVERLAP_MAX = 1000;
const CHUNK_OVERLAP_GAP = 10;

/**
 * Turn one string-backed chunk field into a stored override.
 *
 * Blank or unparseable → `null` (server default). Otherwise clamp into
 * `[min, max]`; a result equal to the server default is also `null`, so an
 * unchanged value is never sent and keeps tracking `CHUNK_SIZE`.
 */
function toOverride(raw: string, min: number, max: number, serverDefault: number | undefined) {
  const parsed = parseInt(raw, 10);
  if (raw.trim() === "" || Number.isNaN(parsed)) return null;
  const value = Math.max(min, Math.min(max, parsed));
  return value === serverDefault ? null : value;
}

/** Normalise the whole chunk draft into the overrides `onSave` receives. */
function normalizeChunkDraft(
  draft: { chunkSize: string; chunkOverlap: string },
  defaults: ChunkDefaults | null,
) {
  const chunkSize = toOverride(draft.chunkSize, CHUNK_SIZE_MIN, CHUNK_SIZE_MAX, defaults?.chunkSize);
  // Overlap must stay below the size that will actually be used. While the
  // defaults are unknown we only apply the absolute cap; the backend still
  // rejects overlap >= size with a 400.
  const effectiveSize = chunkSize ?? defaults?.chunkSize;
  const overlapMax =
    effectiveSize === undefined
      ? CHUNK_OVERLAP_MAX
      : Math.min(CHUNK_OVERLAP_MAX, effectiveSize - CHUNK_OVERLAP_GAP);
  const chunkOverlap = toOverride(draft.chunkOverlap, 0, overlapMax, defaults?.chunkOverlap);
  return { chunkSize, chunkOverlap };
}

/** Form text for a stored override: blank means "server default". */
function fieldText(value: number | null): string {
  return value === null ? "" : String(value);
}

/** Placeholder for a blank chunk field. */
function defaultPlaceholder(value: number | undefined): string {
  return value === undefined ? "Server default" : `${value} (default)`;
}

/** Shared heading style for the page's section titles. */
function sectionHeadingClass(dark: boolean): string {
  return dark
    ? "text-sm font-semibold uppercase tracking-wide text-neutral-400"
    : "text-sm font-semibold uppercase tracking-wide text-neutral-500";
}

/** Settings page shell with section layout and Save / Back controls. */
export function SettingsPage({ settings, onSave, onClose, onToast }: SettingsPageProps) {
  const dark = settings.theme === "dark";
  const defaults = useIngestDefaults();
  const appearanceHeadingId = useId();
  const ingestionHeadingId = useId();
  const [draft, setDraft] = useState({
    chunkSize: fieldText(settings.chunkSize),
    chunkOverlap: fieldText(settings.chunkOverlap),
    theme: settings.theme,
  });
  const [saved, setSaved] = useState(false);

  function handleSave() {
    const next: AppSettings = { ...normalizeChunkDraft(draft, defaults), theme: draft.theme };
    onSave(next);
    setDraft({
      chunkSize: fieldText(next.chunkSize),
      chunkOverlap: fieldText(next.chunkOverlap),
      theme: next.theme,
    });
    setSaved(true);
    setTimeout(() => setSaved(false), 2000);
  }

  // Dirty = the form differs from what is stored; normalisation (clamping,
  // "equal to default → blank") happens on Save.
  const dirty =
    draft.theme !== settings.theme ||
    draft.chunkSize !== fieldText(settings.chunkSize) ||
    draft.chunkOverlap !== fieldText(settings.chunkOverlap);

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

          {/* Appearance section: local display preference (#160). */}
          <section aria-labelledby={appearanceHeadingId} className="space-y-6">
            <h2 id={appearanceHeadingId} className={sectionHeadingClass(dark)}>
              Appearance
            </h2>
            <div className={dark ? "rounded-xl border border-neutral-800 bg-neutral-900 p-5" : "rounded-xl border border-neutral-200 bg-neutral-50 p-5"}>
              <ThemeField
                value={draft.theme}
                dark={dark}
                onChange={(value) => setDraft((d) => ({ ...d, theme: value }))}
              />
            </div>
          </section>

          {/* Ingestion section: optional chunk overrides for chat uploads (#160). */}
          <section aria-labelledby={ingestionHeadingId} className="space-y-6">
            <div>
              <h2 id={ingestionHeadingId} className={sectionHeadingClass(dark)}>
                Ingestion
              </h2>
              <p className={dark ? "mt-1 text-xs text-neutral-500" : "mt-1 text-xs text-neutral-400"}>
                These apply to files you add in a chat. Folders added under Sources
                and the folder watcher always use the server defaults. Leave a field
                blank to use the server default; existing chunks change only when
                the files are added again.
              </p>
            </div>

            <div className={dark ? "rounded-xl border border-neutral-800 bg-neutral-900 p-5 space-y-6" : "rounded-xl border border-neutral-200 bg-neutral-50 p-5 space-y-6"}>
              <NumberField
                label="Chunk size (characters)"
                hint="Characters per chunk. Smaller chunks give sharper citations; larger ones carry more context into each answer. Recommended: 300–800."
                value={draft.chunkSize}
                placeholder={defaultPlaceholder(defaults?.chunkSize)}
                dark={dark}
                onChange={(v) => setDraft((d) => ({ ...d, chunkSize: v }))}
              />
              <NumberField
                label="Chunk overlap (characters)"
                hint="Characters repeated between neighbouring chunks, so a sentence cut at a boundary keeps its context. Recommended: 10–15% of the chunk size."
                value={draft.chunkOverlap}
                placeholder={defaultPlaceholder(defaults?.chunkOverlap)}
                dark={dark}
                onChange={(v) => setDraft((d) => ({ ...d, chunkOverlap: v }))}
              />
            </div>
          </section>

          {/* Integrations section (#82): acts immediately, not via Save. */}
          <section className="space-y-6">
            <div>
              <h2 className={sectionHeadingClass(dark)}>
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
