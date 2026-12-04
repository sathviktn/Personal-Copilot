/**
 * Right-hand artifact rail for the active conversation.
 *
 * Hosts the shared `IngestPanel` (hidden-button mode — pickers are opened via
 * its imperative handle from the chat menus) and lists per-conversation
 * ingest results grouped by upload, with pass/fail counts in the header.
 * Artifacts are a UI memory of what was ingested from this chat, not a hard
 * retrieval boundary.
 */
import { useMemo } from "react";
import type { RefObject } from "react";
import { CheckCircle2, FileText, XCircle } from "lucide-react";
import type { IngestStatus } from "../api/client";
import type { ConversationArtifact } from "../conversationState";
import { isDarkTheme } from "../theme";
import { IngestPanel } from "./IngestPanel";
import type { IngestPanelHandle } from "./IngestPanel";
import type { ThemeMode } from "./SettingsPage";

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
  /** Active UI theme. */
  theme: ThemeMode;
}

/** Right-hand artifact rail for the active conversation. */
export function ArtifactPanel({
  artifacts,
  onIngestComplete,
  ingestPanelRef,
  chunkSize,
  chunkOverlap,
  theme,
}: ArtifactPanelProps) {
  const dark = isDarkTheme(theme);
  const totals = useMemo(() => {
    const files = artifacts.flatMap((artifact) => artifact.files);
    return {
      passed: files.filter((file) => file.status === "ingested").length,
      failed: files.filter((file) => file.status === "failed").length,
    };
  }, [artifacts]);

  return (
    <aside
      className={
        dark
          ? "flex w-86 shrink-0 flex-col border-l border-neutral-800 bg-neutral-950"
          : "flex w-86 shrink-0 flex-col border-l border-neutral-200 bg-neutral-50"
      }
    >
      <div
        className={
          dark
            ? "border-b border-neutral-800 bg-neutral-900 px-4 py-3"
            : "border-b border-neutral-200 bg-white px-4 py-3"
        }
      >
        <div className="flex items-center justify-between">
          <div>
            <h2
              className={
                dark
                  ? "text-sm font-semibold text-neutral-100"
                  : "text-sm font-semibold text-neutral-900"
              }
            >
              Artifacts
            </h2>
            <p className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>
              {totals.passed} added · {totals.failed} skipped
            </p>
          </div>
          <FileText size={18} className={dark ? "text-neutral-400" : "text-neutral-500"} />
        </div>
      </div>

      <div
        className={
          dark
            ? "border-b border-neutral-800 bg-neutral-900 p-4"
            : "border-b border-neutral-200 bg-white p-4"
        }
      >
        <IngestPanel
          ref={ingestPanelRef}
          onIngestComplete={onIngestComplete}
          showButton={false}
          chunkSize={chunkSize}
          chunkOverlap={chunkOverlap}
          theme={theme}
        />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {artifacts.length === 0 ? (
          <div
            className={
              dark
                ? "rounded-lg border border-dashed border-neutral-700 bg-neutral-900 p-4 text-sm text-neutral-400"
                : "rounded-lg border border-dashed border-neutral-300 bg-white p-4 text-sm text-neutral-500"
            }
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
                  className={
                    dark
                      ? "rounded-lg border border-neutral-800 bg-neutral-900 p-3"
                      : "rounded-lg border border-neutral-200 bg-white p-3"
                  }
                >
                  <div className="mb-3">
                    <h3
                      className={
                        dark
                          ? "truncate text-sm font-semibold text-neutral-100"
                          : "truncate text-sm font-semibold text-neutral-900"
                      }
                    >
                      {artifact.folderLabel}
                    </h3>
                    <p className={dark ? "text-xs text-neutral-500" : "text-xs text-neutral-400"}>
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
                          className={
                            dark
                              ? "flex items-start gap-2 rounded-md bg-neutral-800 px-2 py-1.5 text-xs"
                              : "flex items-start gap-2 rounded-md bg-neutral-50 px-2 py-1.5 text-xs"
                          }
                        >
                          <Icon
                            size={14}
                            className={
                              ok
                                ? "mt-0.5 shrink-0 text-emerald-600"
                                : "mt-0.5 shrink-0 text-red-600"
                            }
                          />
                          <div className="min-w-0 flex-1">
                            <div
                              className={
                                dark
                                  ? "truncate font-medium text-neutral-100"
                                  : "truncate font-medium text-neutral-800"
                              }
                            >
                              {basename(file.file_path)}
                            </div>
                            <div
                              className={
                                ok
                                  ? dark
                                    ? "text-[11px] text-neutral-500"
                                    : "text-[11px] text-neutral-400"
                                  : "truncate text-[11px] text-red-600"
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
    </aside>
  );
}
