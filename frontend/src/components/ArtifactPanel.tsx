/**
 * Right-hand artifact rail for the active conversation.
 *
 * Hosts the shared `IngestPanel` (hidden-button mode — pickers are opened via
 * its imperative handle from the chat menus) and lists per-conversation
 * ingest results grouped by upload, with pass/fail counts in the header.
 * Artifacts are a UI memory of what was ingested from this chat, not a hard
 * retrieval boundary.
 *
 * Collapsing (#159): the shell decides `open` (see `useArtifactPane`). Closed,
 * the pane is a slim icon rail on medium+ screens and nothing at all on
 * phones (the shell's top bar has the toggle there). Below `xl` the open
 * pane overlays the chat instead of squeezing it. Either way `IngestPanel`
 * stays mounted inside, because the chat's Upload menus open its hidden
 * pickers through `ingestPanelRef` while the pane is collapsed.
 *
 * Colours are theme tokens: the pane sits on the sunken surface and its
 * header, upload area and result cards on the raised one.
 */
import { useMemo } from "react";
import type { FormEvent, RefObject } from "react";
import {
  CheckCircle2,
  FileText,
  PanelRightClose,
  XCircle,
} from "lucide-react";
import type { IngestStatus } from "../api/client";
import type { ConversationArtifact } from "../conversationState";
import { IngestPanel } from "./IngestPanel";
import type { IngestPanelHandle } from "./IngestPanel";
import { cardClass, cx, iconButtonClass } from "./ui/styles";

/** Return the basename for a relative file path. */
function basename(path: string): string {
  const stripped = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const idx = stripped.lastIndexOf("/");
  return idx === -1 ? stripped : stripped.slice(idx + 1);
}

/** Props for {@link ArtifactPanel}. */
export interface ArtifactPanelProps {
  /** Artifacts recorded on the active conversation, newest first. */
  artifacts: ConversationArtifact[];
  /** Called with the final ingest status when an upload finishes. */
  onIngestComplete: (status: IngestStatus) => void;
  /** Imperative handle so chat menus can open pickers / start Drive runs. */
  ingestPanelRef: RefObject<IngestPanelHandle | null>;
  /** Chunk overrides forwarded to uploads; `null` = server default (#160). */
  chunkSize: number | null;
  chunkOverlap: number | null;
  /** Whether the full pane shows (false = slim rail / hidden on phones). */
  open: boolean;
  /**
   * Toggle request from the pane's own controls. Also fired with `true` when
   * the user picks files, so upload progress is never hidden.
   */
  onOpenChange: (open: boolean) => void;
  /** Every `IngestPanel` status change, for the first-run guide (#207). */
  onIngestStatusChange?: (status: IngestStatus) => void;
}

/**
 * True when a change event comes from a file picker with files chosen.
 * Must run in the capture phase: `IngestPanel`'s own handler clears the
 * input (`value = ""`), which empties `files` before the event bubbles up.
 */
function isFilePick(event: FormEvent<HTMLElement>): boolean {
  const target = event.target;
  return (
    target instanceof HTMLInputElement &&
    target.type === "file" &&
    (target.files?.length ?? 0) > 0
  );
}

/** Right-hand artifact rail for the active conversation. */
export function ArtifactPanel({
  artifacts,
  onIngestComplete,
  ingestPanelRef,
  chunkSize,
  chunkOverlap,
  open,
  onOpenChange,
  onIngestStatusChange,
}: ArtifactPanelProps) {
  const totals = useMemo(() => {
    const files = artifacts.flatMap((artifact) => artifact.files);
    return {
      passed: files.filter((file) => file.status === "ingested").length,
      failed: files.filter((file) => file.status === "failed").length,
    };
  }, [artifacts]);

  const colours = "border-border bg-surface-sunken";
  // Open: a fixed overlay drawer below xl, a static column from xl up.
  // Closed: a slim rail from md up, display:none on phones.
  const layout = open
    ? "fixed inset-y-0 right-0 z-30 flex w-full max-w-sm flex-col border-l shadow-overlay xl:static xl:z-auto xl:w-86 xl:max-w-none xl:shrink-0 xl:shadow-none"
    : "hidden w-11 shrink-0 flex-col items-center border-l py-3 md:flex";

  return (
    <>
      {open && (
        // Backdrop for the overlay layout only; a click outside closes it.
        <button
          type="button"
          tabIndex={-1}
          aria-label="Close artifacts"
          onClick={() => onOpenChange(false)}
          className="fixed inset-0 z-20 bg-surface-sunken/70 xl:hidden"
        />
      )}
      <aside
        aria-label="Artifacts pane"
        className={cx(layout, colours)}
        onChangeCapture={(event) => {
          if (isFilePick(event)) onOpenChange(true);
        }}
      >
        {!open && (
          <button
            type="button"
            onClick={() => onOpenChange(true)}
            aria-label="Show artifacts"
            aria-expanded={false}
            title="Show artifacts"
            className={cx(iconButtonClass(), "relative")}
          >
            <FileText size={16} aria-hidden="true" />
            {artifacts.length > 0 && (
              <span className="tabular absolute -top-1 -right-1 rounded-full bg-success-soft px-1.5 text-[10px] font-medium text-success">
                {artifacts.length}
              </span>
            )}
          </button>
        )}
        {/* `hidden` (not unmounting) keeps IngestPanel's pickers alive. */}
        <div hidden={!open} className="flex min-h-0 w-full flex-1 flex-col">
          <div
            className="border-b border-border bg-surface-raised px-4 py-3"
          >
            <div className="flex items-center justify-between">
              <div>
                <h2
                  className="text-base font-semibold text-text"
                >
                  Artifacts
                </h2>
                <p className="tabular text-xs text-text-muted">
                  {totals.passed} added · {totals.failed} skipped
                </p>
              </div>
              <button
                type="button"
                onClick={() => onOpenChange(false)}
                aria-label="Hide artifacts"
                aria-expanded={true}
                title="Hide artifacts"
                className={iconButtonClass("sm")}
              >
                <PanelRightClose size={16} aria-hidden="true" />
              </button>
            </div>
          </div>

          <div
            className="border-b border-border bg-surface-raised p-4"
          >
            <IngestPanel
              ref={ingestPanelRef}
              onIngestComplete={onIngestComplete}
              onStatusChange={onIngestStatusChange}
              showButton={false}
              chunkSize={chunkSize}
              chunkOverlap={chunkOverlap}
            />
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto p-4">
            {artifacts.length === 0 ? (
              <div
                className="rounded-lg border border-dashed border-border bg-surface-raised p-4 text-sm text-text-muted"
              >
                Add files in this chat to see successful and failed results here.
              </div>
            ) : (
              <div className="space-y-4">
                {artifacts.map((artifact) => {
                  const passed = artifact.files.filter(
                    (file) => file.status === "ingested",
                  );
                  const failed = artifact.files.filter(
                    (file) => file.status === "failed",
                  );
                  return (
                    <section
                      key={artifact.id}
                      className={cx(cardClass(), "p-3")}
                    >
                      <div className="mb-3">
                        <h3
                          className="truncate text-sm font-semibold text-text"
                        >
                          {artifact.folderLabel}
                        </h3>
                        <p className="tabular text-xs text-text-muted">
                          {new Date(artifact.createdAt).toLocaleString()}
                        </p>
                      </div>

                      <div className="space-y-2">
                        {[...passed, ...failed].map((file) => {
                          const ok = file.status === "ingested";
                          const Icon = ok ? CheckCircle2 : XCircle;
                          return (
                            <div
                              key={`${artifact.id}-${file.file_path}`}
                              className="flex items-start gap-2 rounded-md bg-surface-sunken px-2 py-1.5 text-xs"
                            >
                              <Icon
                                size={14}
                                aria-hidden="true"
                                className={
                                  ok
                                    ? "mt-0.5 shrink-0 text-success"
                                    : "mt-0.5 shrink-0 text-danger"
                                }
                              />
                              <div className="min-w-0 flex-1">
                                <div
                                  className="truncate font-medium text-text"
                                >
                                  {basename(file.file_path)}
                                </div>
                                <div
                                  className={
                                    ok
                                      ? "tabular font-mono text-[11px] text-text-muted"
                                      : "truncate text-[11px] text-danger"
                                  }
                                >
                                  {ok ? `${file.chunks} chunks` : file.error}
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </section>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </aside>
    </>
  );
}
