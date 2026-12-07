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
 *
 * Styling uses theme tokens and the shared recipes in `ui/styles.ts`, so the
 * page never branches on the theme for colour; the Sun/Moon icons are fixed
 * labels for the two options, not a reflection of the current theme.
 */
import { useEffect, useId, useRef, useState } from "react";
import { ArrowLeft, Moon, Settings, Sun } from "lucide-react";
import type { UseGmailResult } from "../hooks/useGmail";
import { useIngestDefaults } from "../hooks/useIngestDefaults";
import type { ChunkDefaults } from "../hooks/useIngestDefaults";
import { GmailCard } from "./GmailCard";
import { buttonClass, cardClass, cx, inputClass } from "./ui/styles";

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
  /** The shell's one Gmail instance (#256), shown by the Gmail card. */
  gmail: UseGmailResult;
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
}: {
  label: string;
  hint: string;
  value: string;
  /** Shown while the field is blank, i.e. while the server default applies. */
  placeholder: string;
  onChange: (v: string) => void;
}) {
  const inputId = useId();
  const hintId = useId();

  function handleChange(e: React.ChangeEvent<HTMLInputElement>) {
    onChange(e.target.value);
  }

  return (
    <div className="space-y-1">
      <label htmlFor={inputId} className="block text-sm font-medium text-text">
        {label}
      </label>
      <p id={hintId} className="text-xs text-text-muted">{hint}</p>
      <input
        id={inputId}
        type="number"
        value={value}
        placeholder={placeholder}
        aria-describedby={hintId}
        onChange={handleChange}
        // inputClass() is full width; these fields hold a few digits, so cap at w-40.
        className={cx(inputClass(), "max-w-40 font-mono tabular")}
      />
    </div>
  );
}

/** Classes for one segment of the Light/Dark switch. */
function segmentClass(selected: boolean): string {
  return cx(
    "flex items-center gap-2 rounded-sm px-3 py-1.5 text-sm transition-colors duration-150",
    selected ? "bg-surface-raised text-text shadow-sm" : "text-text-muted hover:text-text",
  );
}

/** Two-option theme switch used by the settings page. */
function ThemeField({
  value,
  onChange,
}: {
  value: ThemeMode;
  onChange: (value: ThemeMode) => void;
}) {
  return (
    <div className="space-y-3">
      <div>
        <label className="block text-sm font-medium text-text">
          Theme
        </label>
        <p className="text-xs text-text-muted">
          Choose the UI theme used across the chat, sidebar, and settings pages.
        </p>
      </div>
      {/* Segmented control: sunken track, the selected option lifted onto the raised surface. */}
      <div className="inline-flex rounded-md bg-surface-sunken p-0.5">
        <button
          type="button"
          onClick={() => onChange("light")}
          className={segmentClass(value === "light")}
        >
          <Sun size={16} aria-hidden="true" />
          Light
        </button>
        <button
          type="button"
          onClick={() => onChange("dark")}
          className={segmentClass(value === "dark")}
        >
          <Moon size={16} aria-hidden="true" />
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

/** Shared style for the page's section labels (sentence case, muted). */
const SECTION_HEADING = "text-xs font-medium text-text-muted";

/** Settings page shell with section layout and Save / Back controls. */
export function SettingsPage({ settings, onSave, onClose, gmail }: SettingsPageProps) {
  const defaults = useIngestDefaults();
  const appearanceHeadingId = useId();
  const ingestionHeadingId = useId();
  const [draft, setDraft] = useState({
    chunkSize: fieldText(settings.chunkSize),
    chunkOverlap: fieldText(settings.chunkOverlap),
    theme: settings.theme,
  });
  const [saved, setSaved] = useState(false);
  // The "Saved" hint's timer; cleared on unmount so a page closed within
  // two seconds of Save leaves nothing behind (#256).
  const savedTimer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (savedTimer.current !== null) window.clearTimeout(savedTimer.current);
    },
    [],
  );

  function handleSave() {
    const next: AppSettings = { ...normalizeChunkDraft(draft, defaults), theme: draft.theme };
    onSave(next);
    setDraft({
      chunkSize: fieldText(next.chunkSize),
      chunkOverlap: fieldText(next.chunkOverlap),
      theme: next.theme,
    });
    setSaved(true);
    if (savedTimer.current !== null) window.clearTimeout(savedTimer.current);
    savedTimer.current = window.setTimeout(() => setSaved(false), 2000);
  }

  // Dirty = the form differs from what is stored; normalisation (clamping,
  // "equal to default → blank") happens on Save.
  const dirty =
    draft.theme !== settings.theme ||
    draft.chunkSize !== fieldText(settings.chunkSize) ||
    draft.chunkOverlap !== fieldText(settings.chunkOverlap);

  return (
    <div className="flex h-full flex-col bg-surface text-text">
      {/* Header */}
      <div className="flex items-center gap-3 border-b border-border px-6 py-4">
        <button
          type="button"
          onClick={onClose}
          className={buttonClass("ghost", "sm")}
        >
          <ArrowLeft size={14} aria-hidden="true" />
          Back
        </button>
        <div className="flex items-center gap-2">
          <Settings size={16} className="text-text-muted" aria-hidden="true" />
          <h1 className="text-lg font-semibold text-text">Settings</h1>
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto px-6 py-8">
        <div className="mx-auto max-w-lg space-y-10">

          {/* Appearance section: local display preference (#160). */}
          <section aria-labelledby={appearanceHeadingId} className="space-y-3">
            <h2 id={appearanceHeadingId} className={SECTION_HEADING}>
              Appearance
            </h2>
            <div className={cx(cardClass(), "p-5")}>
              <ThemeField
                value={draft.theme}
                onChange={(value) => setDraft((d) => ({ ...d, theme: value }))}
              />
            </div>
          </section>

          {/* Ingestion section: optional chunk overrides for chat uploads (#160). */}
          <section aria-labelledby={ingestionHeadingId} className="space-y-3">
            <div>
              <h2 id={ingestionHeadingId} className={SECTION_HEADING}>
                Ingestion
              </h2>
              <p className="mt-1 text-xs text-text-muted">
                These apply to files you add in a chat. Folders added under Sources
                and the folder watcher always use the server defaults. Leave a field
                blank to use the server default; existing chunks change only when
                the files are added again.
              </p>
            </div>

            <div className={cx(cardClass(), "space-y-6 p-5")}>
              <NumberField
                label="Chunk size (characters)"
                hint="Characters per chunk. Smaller chunks give sharper citations; larger ones carry more context into each answer. Recommended: 300–800."
                value={draft.chunkSize}
                placeholder={defaultPlaceholder(defaults?.chunkSize)}
                onChange={(v) => setDraft((d) => ({ ...d, chunkSize: v }))}
              />
              <NumberField
                label="Chunk overlap (characters)"
                hint="Characters repeated between neighbouring chunks, so a sentence cut at a boundary keeps its context. Recommended: 10–15% of the chunk size."
                value={draft.chunkOverlap}
                placeholder={defaultPlaceholder(defaults?.chunkOverlap)}
                onChange={(v) => setDraft((d) => ({ ...d, chunkOverlap: v }))}
              />
            </div>
          </section>

          {/* Integrations section (#82): acts immediately, not via Save. */}
          <section className="space-y-3">
            <div>
              <h2 className={SECTION_HEADING}>
                Integrations
              </h2>
              <p className="mt-1 text-xs text-text-muted">
                Actions here apply right away.
              </p>
            </div>
            <GmailCard gmail={gmail} />
          </section>

        </div>
      </div>

      {/* Footer */}
      <div className="border-t border-border bg-surface-raised px-6 py-4">
        <div className="mx-auto flex max-w-lg items-center gap-3">
          <button
            type="button"
            onClick={handleSave}
            disabled={!dirty}
            className={buttonClass("primary")}
          >
            Save
          </button>
          {saved && (
            <span className="text-sm text-success">Saved</span>
          )}
          {!saved && dirty && (
            <span className="text-xs text-text-muted">Unsaved changes</span>
          )}
        </div>
      </div>
    </div>
  );
}
