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
 * - Colours are theme tokens (`bg-surface`, `text-text-muted`, ...), so the
 *   view never branches on the theme; paths and counts are set in mono.
 */
import { ArrowLeft, BookOpenText, FileText, RefreshCw, X } from "lucide-react";
import type { KnowledgeFile } from "../api/client";
import type { UseKnowledgeResult } from "../hooks/useKnowledge";
import { countOf, formatIndexedAt, knowledgeSummaryLine, passageLabel } from "../knowledgeDisplay";
import { badgeClass, buttonClass, cardClass, cx, iconButtonClass, skeletonClass } from "./ui/styles";

/** Props for {@link IndexedFilesPanel}. */
export interface IndexedFilesPanelProps {
  /** State and actions from `useKnowledge`. */
  knowledge: UseKnowledgeResult;
  onClose: () => void;
}

/** Full-pane, read-only view of the indexed documents and their passages. */
export function IndexedFilesPanel({ knowledge, onClose }: IndexedFilesPanelProps) {
  const { summary, error, loading, selected } = knowledge;
  const empty = summary !== null && summary.files === 0;
  return (
    <div
      data-testid="indexed-files-panel"
      className="flex h-full min-w-0 flex-col overflow-y-auto bg-surface p-4 text-text sm:p-6"
    >
      <PanelHeader onRefresh={knowledge.refresh} onClose={onClose} />
      {summary !== null && !empty && (
        <p className="tabular mb-4 text-sm text-text-muted">{knowledgeSummaryLine(summary)}</p>
      )}
      {error && (
        <p role="alert" className="mb-4 text-sm text-danger">
          {error}
        </p>
      )}
      {loading && summary === null && <Status text="Loading indexed files…" />}
      {empty && <EmptyState />}
      {summary !== null && !empty && selected === null && (
        <FileList files={knowledge.files} onOpen={knowledge.openFile} />
      )}
      {selected !== null && <OpenFile knowledge={knowledge} />}
    </div>
  );
}

/** Title row with refresh and close. */
function PanelHeader({
  onRefresh,
  onClose,
}: {
  onRefresh: () => Promise<void>;
  onClose: () => void;
}) {
  return (
    <div className="mb-2 flex items-center justify-between gap-2">
      <h1 className="text-lg font-semibold">Indexed files</h1>
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => void onRefresh()}
          aria-label="Refresh indexed files"
          title="Refresh indexed files"
          className={iconButtonClass("sm")}
        >
          <RefreshCw size={16} aria-hidden="true" />
        </button>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close indexed files"
          className={iconButtonClass("sm")}
        >
          <X size={16} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}

/**
 * Loading state: skeleton lines for the content, plus the live-region label
 * screen readers (and tests) read.
 */
function Status({ text }: { text: string }) {
  return (
    <div className="space-y-2 py-2">
      <p role="status" className="text-sm text-text-muted">
        {text}
      </p>
      <div className={cx(skeletonClass(), "h-3 w-2/3")} aria-hidden="true" />
      <div className={cx(skeletonClass(), "h-3 w-1/2")} aria-hidden="true" />
    </div>
  );
}

/** What to do when nothing is indexed yet. */
function EmptyState() {
  return (
    <div className="rounded-lg border border-dashed border-border p-6 text-center">
      <div className="mx-auto mb-3 flex h-9 w-9 items-center justify-center rounded-lg bg-accent-soft text-accent-text">
        <FileText size={18} aria-hidden="true" />
      </div>
      <p className="text-sm font-medium text-text">Nothing indexed yet</p>
      <p className="mt-1 text-sm text-text-muted">
        Add a folder in Sources, or upload files in a chat. They show up here
        once they are indexed.
      </p>
    </div>
  );
}

/** One button per indexed document. */
function FileList({
  files,
  onOpen,
}: {
  files: KnowledgeFile[];
  onOpen: (filePath: string) => Promise<void>;
}) {
  return (
    <ul aria-label="Indexed files" className="space-y-2">
      {files.map((file) => (
        <li key={file.file_path}>
          <button
            type="button"
            onClick={() => void onOpen(file.file_path)}
            className={cx(cardClass(true), "w-full px-3 py-2 text-left")}
          >
            <span className="block font-mono text-sm break-all">{file.file_path}</span>
            <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-muted">
              <span className="tabular">{countOf(file.passages, "passage")}</span>
              <span aria-hidden="true">·</span>
              <span>indexed {formatIndexedAt(file.indexed_at)}</span>
              {file.has_wiki_page && (
                <span className={badgeClass("accent")}>
                  <BookOpenText size={12} aria-hidden="true" />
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
function OpenFile({ knowledge }: { knowledge: UseKnowledgeResult }) {
  const { selected, passages, passagesTotal, passagesLoading, passagesError, hasMore } = knowledge;
  const path = selected ?? "";
  return (
    <div className="space-y-3">
      <button type="button" onClick={knowledge.closeFile} className={buttonClass("secondary", "sm")}>
        <ArrowLeft size={14} aria-hidden="true" />
        All files
      </button>
      <h2 className="font-mono text-base font-semibold break-all">{path}</h2>
      {passagesTotal > 0 && (
        <p className="tabular text-xs text-text-muted">
          Showing {passages.length} of {countOf(passagesTotal, "passage")}
        </p>
      )}
      {passagesError && (
        <p role="alert" className="text-sm text-danger">
          {passagesError}
        </p>
      )}
      <ol aria-label="Passages" className="space-y-2">
        {passages.map((passage, index) => (
          <li key={`${index}-${passage.page_number}-${passage.chunk_index}`} className={cx(cardClass(), "p-3")}>
            <p className="tabular mb-1 text-xs font-medium text-text-muted">
              {passageLabel(path, passage, index, passagesTotal)}
            </p>
            <p className="text-sm break-words whitespace-pre-wrap">{passage.text}</p>
          </li>
        ))}
      </ol>
      {passagesLoading && <Status text="Loading passages…" />}
      {hasMore && !passagesLoading && (
        <button type="button" onClick={() => void knowledge.loadMore()} className={buttonClass("secondary", "sm")}>
          Load more passages
        </button>
      )}
    </div>
  );
}
