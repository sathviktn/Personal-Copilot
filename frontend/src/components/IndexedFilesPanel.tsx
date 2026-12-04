/**
 * Indexed files view (#183): which files and passages the assistant
 * answers from, read-only, inside the app.
 *
 * Opened from the Knowledge base panel in the sidebar (or the rail's
 * "Indexed files" button) as a main-pane view like Sources. Presentational:
 * all data and actions come from `useKnowledge`, which the shell owns so it
 * can refresh the view when an ingest, sync or wiki compile finishes.
 *
 * Layout decisions:
 *
 * - **List, then file.** Opening a file replaces the list with its passages
 *   ("All files" goes back) instead of a side-by-side split, so the same
 *   layout works in the full pane, at tablet width (~800 px) and on a phone
 *   (~375 px) with no horizontal scroll.
 * - **Long paths wrap** (`break-all`): a deep path is the one thing a user
 *   needs to read in full, so it is never truncated.
 * - **Passages keep their line breaks** (`whitespace-pre-wrap`): they are
 *   shown exactly as indexed, which is the point of the view.
 * - Nothing here edits or deletes; Sources owns that.
 */
import { ArrowLeft, BookOpenText, FileText, Loader2, RefreshCw, X } from "lucide-react";
import type { KnowledgeFile } from "../api/client";
import type { UseKnowledgeResult } from "../hooks/useKnowledge";
import { countOf, formatIndexedAt, knowledgeSummaryLine, passageLabel } from "../knowledgeDisplay";
import { isDarkTheme } from "../theme";
import type { ThemeMode } from "./SettingsPage";

/** Props for {@link IndexedFilesPanel}. */
export interface IndexedFilesPanelProps {
  /** State and actions from `useKnowledge`. */
  knowledge: UseKnowledgeResult;
  theme: ThemeMode;
  onClose: () => void;
}

/** Muted secondary text colour for the active theme. */
function muted(dark: boolean): string {
  return dark ? "text-neutral-400" : "text-neutral-500";
}

/** Full-pane, read-only view of the indexed documents and their passages. */
export function IndexedFilesPanel({ knowledge, theme, onClose }: IndexedFilesPanelProps) {
  const dark = isDarkTheme(theme);
  const { summary, error, loading, selected } = knowledge;
  const empty = summary !== null && summary.files === 0;
  return (
    <div
      data-testid="indexed-files-panel"
      className={
        dark
          ? "flex h-full min-w-0 flex-col overflow-y-auto bg-neutral-950 p-4 text-neutral-100 sm:p-6"
          : "flex h-full min-w-0 flex-col overflow-y-auto bg-white p-4 text-neutral-900 sm:p-6"
      }
    >
      <PanelHeader dark={dark} onRefresh={knowledge.refresh} onClose={onClose} />
      {summary !== null && !empty && (
        <p className={`mb-4 text-sm ${muted(dark)}`}>{knowledgeSummaryLine(summary)}</p>
      )}
      {error && (
        <p role="alert" className="mb-4 text-sm text-red-600">
          {error}
        </p>
      )}
      {loading && summary === null && <Status text="Loading indexed files…" dark={dark} />}
      {empty && <EmptyState dark={dark} />}
      {summary !== null && !empty && selected === null && (
        <FileList files={knowledge.files} dark={dark} onOpen={knowledge.openFile} />
      )}
      {selected !== null && <OpenFile knowledge={knowledge} dark={dark} />}
    </div>
  );
}

/** Title row with refresh and close. */
function PanelHeader({
  dark,
  onRefresh,
  onClose,
}: {
  dark: boolean;
  onRefresh: () => Promise<void>;
  onClose: () => void;
}) {
  const iconButton = dark
    ? "rounded-md p-1.5 text-neutral-400 hover:bg-neutral-800"
    : "rounded-md p-1.5 text-neutral-500 hover:bg-neutral-100";
  return (
    <div className="mb-2 flex items-center justify-between gap-2">
      <h1 className="text-lg font-semibold">Indexed files</h1>
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => void onRefresh()}
          aria-label="Refresh indexed files"
          title="Refresh indexed files"
          className={iconButton}
        >
          <RefreshCw size={16} />
        </button>
        <button type="button" onClick={onClose} aria-label="Close indexed files" className={iconButton}>
          <X size={18} />
        </button>
      </div>
    </div>
  );
}

/** A spinner with a live-region label. */
function Status({ text, dark }: { text: string; dark: boolean }) {
  return (
    <p role="status" className={`flex items-center gap-2 py-2 text-sm ${muted(dark)}`}>
      <Loader2 size={14} className="animate-spin" />
      {text}
    </p>
  );
}

/** What to do when nothing is indexed yet. */
function EmptyState({ dark }: { dark: boolean }) {
  return (
    <div
      className={
        dark
          ? "rounded-lg border border-dashed border-neutral-800 p-6 text-center"
          : "rounded-lg border border-dashed border-neutral-300 p-6 text-center"
      }
    >
      <FileText size={20} className={`mx-auto mb-2 ${muted(dark)}`} />
      <p className="text-sm font-medium">Nothing indexed yet</p>
      <p className={`mt-1 text-sm ${muted(dark)}`}>
        Add a folder in Sources, or upload files in a chat. They show up here
        once they are indexed.
      </p>
    </div>
  );
}

/** One button per indexed document. */
function FileList({
  files,
  dark,
  onOpen,
}: {
  files: KnowledgeFile[];
  dark: boolean;
  onOpen: (filePath: string) => Promise<void>;
}) {
  const row = dark
    ? "w-full rounded-lg border border-neutral-800 px-3 py-2 text-left hover:border-neutral-600 hover:bg-neutral-900"
    : "w-full rounded-lg border border-neutral-200 px-3 py-2 text-left hover:border-neutral-400 hover:bg-neutral-50";
  return (
    <ul aria-label="Indexed files" className="space-y-2">
      {files.map((file) => (
        <li key={file.file_path}>
          <button type="button" onClick={() => void onOpen(file.file_path)} className={row}>
            <span className="block text-sm font-medium break-all">{file.file_path}</span>
            <span className={`mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs ${muted(dark)}`}>
              <span>{countOf(file.passages, "passage")}</span>
              <span aria-hidden="true">·</span>
              <span>indexed {formatIndexedAt(file.indexed_at)}</span>
              {file.has_wiki_page && (
                <span
                  className={
                    dark
                      ? "inline-flex items-center gap-1 rounded-full bg-emerald-950 px-2 py-0.5 text-emerald-300"
                      : "inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-emerald-700"
                  }
                >
                  <BookOpenText size={11} />
                  Wiki page
                </span>
              )}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The open file: its passages in order, with "Load more" paging. */
function OpenFile({ knowledge, dark }: { knowledge: UseKnowledgeResult; dark: boolean }) {
  const { selected, passages, passagesTotal, passagesLoading, passagesError, hasMore } = knowledge;
  const path = selected ?? "";
  const card = dark ? "rounded-lg border border-neutral-800 p-3" : "rounded-lg border border-neutral-200 p-3";
  const secondaryButton = dark
    ? "rounded-md border border-neutral-700 px-3 py-1.5 text-xs text-neutral-100 hover:bg-neutral-800"
    : "rounded-md border border-neutral-300 px-3 py-1.5 text-xs text-neutral-800 hover:bg-neutral-100";
  return (
    <div className="space-y-3">
      <button type="button" onClick={knowledge.closeFile} className={`inline-flex items-center gap-1 ${secondaryButton}`}>
        <ArrowLeft size={14} />
        All files
      </button>
      <h2 className="text-base font-semibold break-all">{path}</h2>
      {passagesTotal > 0 && (
        <p className={`text-xs ${muted(dark)}`}>
          Showing {passages.length} of {countOf(passagesTotal, "passage")}
        </p>
      )}
      {passagesError && (
        <p role="alert" className="text-sm text-red-600">
          {passagesError}
        </p>
      )}
      <ol aria-label="Passages" className="space-y-2">
        {passages.map((passage, index) => (
          <li key={`${index}-${passage.page_number}-${passage.chunk_index}`} className={card}>
            <p className={`mb-1 text-xs font-medium ${muted(dark)}`}>
              {passageLabel(path, passage, index, passagesTotal)}
            </p>
            <p className="text-sm break-words whitespace-pre-wrap">{passage.text}</p>
          </li>
        ))}
      </ol>
      {passagesLoading && <Status text="Loading passages…" dark={dark} />}
      {hasMore && !passagesLoading && (
        <button type="button" onClick={() => void knowledge.loadMore()} className={secondaryButton}>
          Load more passages
        </button>
      )}
    </div>
  );
}
