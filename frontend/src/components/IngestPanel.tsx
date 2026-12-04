/**
 * Browser-folder ingestion panel.
 *
 * Phase 1 now treats the browser picker as the primary local ingest
 * path: the user clicks one button, chooses a folder, and the frontend
 * uploads the selected files with their folder-relative paths. The
 * backend reconstructs those paths in a temporary directory and returns
 * per-file artifact rows so users can see exactly what indexed and what
 * failed.
 */
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import {
  FileUp,
  CheckCircle2,
  FolderOpen,
  Loader2,
  UploadCloud,
  XCircle,
} from "lucide-react";
import { api, ApiError, TERMINAL_INGEST_STATES } from "../api/client";
import type { IngestFileResult, IngestStatus } from "../api/client";
import type { ThemeMode } from "./SettingsPage";

/** Props for {@link IngestPanel}. */
interface IngestPanelProps {
  /**
   * Fired once when ingestion finishes. The active conversation stores
   * the returned artifacts in its right-hand artifact panel.
   */
  onIngestComplete?: (status: IngestStatus) => void;
  /** Show the built-in folder button. Composer uses the ref instead. */
  showButton?: boolean;
  /** Characters per chunk; `null`/undefined is not sent, so the server default applies (#160). */
  chunkSize?: number | null;
  /** Characters of overlap; `null`/undefined is not sent, so the server default applies. */
  chunkOverlap?: number | null;
  /** Active app theme so the panel matches the surrounding shell. */
  theme?: ThemeMode;
  /**
   * Fired with every status change, including the initial idle one, so the
   * first-run guide (#207) can mirror progress without a second poller.
   */
  onStatusChange?: (status: IngestStatus) => void;
}

/** Imperative handle used by the chat composer ingest button. */
export interface IngestPanelHandle {
  /** Open the native browser folder picker for the active chat. */
  openPicker: () => void;
  /** Explicit alias for callers that want to name the folder flow. */
  openFolderPicker: () => void;
  /** Open the native browser file picker for one or more files. */
  openFilePicker: () => void;
  /** Start a Google Drive ingest inside the same polling/artifact flow. */
  ingestGoogleDrive: (folderId: string) => Promise<void>;
  /** Open the Google Drive OAuth connection flow. */
  connectGoogleDrive: () => Promise<void>;
}

/** File input with Chromium's folder-picking extension. */
type DirectoryInput = HTMLInputElement & {
  webkitdirectory: boolean;
  directory: boolean;
};

/** How often to poll `GET /ingest/status` while a job is running. */
const POLL_INTERVAL_MS = 1000;
/** Safety cap so a hung backend doesn't poll forever. */
const POLL_TIMEOUT_MS = 10 * 60 * 1000;

/** Return the display name for a browser-picked folder selection. */
function folderLabel(files: File[]): string {
  const first = files[0] as File & { webkitRelativePath?: string };
  const relative = first.webkitRelativePath;
  if (!relative) return "Selected folder";
  return relative.split("/")[0] || "Selected folder";
}

/** Return the display name for a manual file selection. */
function filesLabel(files: File[]): string {
  if (files.length === 1) return files[0].name;
  return "Selected files";
}

/**
 * One-line summary under the progress bar (#160).
 *
 * A partial upload says how many files were added and how many skipped,
 * instead of reading as a failure.
 */
function summaryLine(status: IngestStatus): string {
  if (status.state === "running") {
    return `${status.documents_done}/${status.documents || "?"} files scanned`;
  }
  const added = `${status.documents} ${status.documents === 1 ? "file" : "files"} added`;
  const skipped = status.failed ?? 0;
  if (status.state === "partial") {
    return `${added} · ${skipped} skipped · ${status.chunks} chunks`;
  }
  if (status.state === "error" && skipped > 0) {
    return `${skipped} skipped`;
  }
  return `${added} · ${status.chunks} chunks`;
}

/** Split file artifacts into successful and failed groups. */
function grouped(files: IngestFileResult[]) {
  return {
    added: files.filter((file) => file.status === "ingested"),
    failed: files.filter((file) => file.status === "failed"),
  };
}

/** Render a compact scrollable file-result list. */
function FileResultList({
  title,
  files,
  tone,
}: {
  title: string;
  files: IngestFileResult[];
  tone: "success" | "danger";
}) {
  const Icon = tone === "success" ? CheckCircle2 : XCircle;
  const iconClass = tone === "success" ? "text-emerald-600" : "text-red-600";

  return (
    <section className="min-h-0">
      <div className="mb-2 flex items-center justify-between">
        <h3 className="text-xs font-semibold text-neutral-700">{title}</h3>
        <span className="rounded-full bg-neutral-100 px-2 py-0.5 text-[11px] text-neutral-500">
          {files.length}
        </span>
      </div>
      <div className="max-h-36 space-y-1 overflow-y-auto rounded-md border border-neutral-200 bg-neutral-50 p-2">
        {files.length === 0 ? (
          <p className="text-xs text-neutral-400">No files</p>
        ) : (
          files.map((file) => (
            <div
              key={`${file.status}-${file.file_path}`}
              className="flex items-start gap-2 rounded bg-white px-2 py-1.5 text-xs"
            >
              <Icon size={14} className={`mt-0.5 shrink-0 ${iconClass}`} />
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium text-neutral-800">
                  {file.file_path}
                </div>
                {file.error ? (
                  <div className="truncate text-[11px] text-red-600">
                    {file.error}
                  </div>
                ) : (
                  <div className="text-[11px] text-neutral-400">
                    {file.chunks} chunks
                  </div>
                )}
              </div>
            </div>
          ))
        )}
      </div>
    </section>
  );
}

/**
 * Render the active-chat ingest control.
 *
 * The visible button always triggers the native folder picker. The hidden
 * input is reset after every selection so picking the same folder twice
 * still fires `onChange`.
 */
export const IngestPanel = forwardRef<IngestPanelHandle, IngestPanelProps>(
  function IngestPanel({ onIngestComplete, showButton = true, chunkSize, chunkOverlap, theme = "light", onStatusChange }, ref) {
  const dark = theme === "dark";
  const folderInputRef = useRef<DirectoryInput | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const pollRef = useRef<number | null>(null);
  const pollStartRef = useRef<number>(0);
  const completeFiredRef = useRef(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [status, setStatus] = useState<IngestStatus>({
    state: "idle",
    progress: 0,
    folder_label: null,
    documents: 0,
    documents_done: 0,
    chunks: 0,
    files: [],
    error: null,
  });

  // Report status to the parent; a callback, not state here, so no loop.
  useEffect(() => {
    onStatusChange?.(status);
  }, [status, onStatusChange]);

  useEffect(() => {
    return () => {
      if (pollRef.current !== null) {
        window.clearTimeout(pollRef.current);
      }
    };
  }, []);

  function stopPolling() {
    if (pollRef.current !== null) {
      window.clearTimeout(pollRef.current);
      pollRef.current = null;
    }
  }

  const openPicker = useCallback(() => {
    if (status.state === "running") return;
    folderInputRef.current?.click();
  }, [status.state]);

  const openFilePicker = useCallback(() => {
    if (status.state === "running") return;
    fileInputRef.current?.click();
  }, [status.state]);

  const connectGoogleDrive = useCallback(async () => {
    const { authorization_url } = await api.googleDriveAuthUrl();
    window.open(authorization_url, "_blank", "noopener,noreferrer");
  }, []);

  const startPolling = useCallback(() => {
    stopPolling();
    pollStartRef.current = Date.now();
    completeFiredRef.current = false;

    async function poll() {
      if (Date.now() - pollStartRef.current > POLL_TIMEOUT_MS) {
        stopPolling();
        setStatus((s) => ({
          ...s,
          state: "error",
          error: "Ingestion timed out after 10 minutes",
        }));
        return;
      }
      try {
        const next = await api.ingestStatus();
        setStatus(next);
        if (TERMINAL_INGEST_STATES.includes(next.state)) {
          stopPolling();
          if (!completeFiredRef.current) {
            completeFiredRef.current = true;
            onIngestComplete?.(next);
          }
          return;
        }
      } catch {
        // Polling is intentionally tolerant while the backend reloads.
      }
      pollRef.current = window.setTimeout(poll, POLL_INTERVAL_MS);
    }

    pollRef.current = window.setTimeout(poll, POLL_INTERVAL_MS);
  }, [onIngestComplete]);

  const ingestGoogleDrive = useCallback(async (folderId: string) => {
    const effectiveFolderId = folderId.trim() || "root";
    setSubmitError(null);
    setStatus({
      state: "running",
      progress: 0,
      folder_label: `Google Drive: ${effectiveFolderId}`,
      documents: 0,
      documents_done: 0,
      chunks: 0,
      files: [],
      error: null,
    });

    try {
      await api.ingest({
        source: {
          type: "google_drive",
          folder_id: effectiveFolderId,
        },
      });
      startPolling();
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Ingestion failed";
      setSubmitError(message);
      setStatus((s) => ({ ...s, state: "error", error: message }));
      throw err;
    }
  }, [startPolling]);

  useImperativeHandle(
    ref,
    () => ({
      openPicker,
      openFolderPicker: openPicker,
      openFilePicker,
      ingestGoogleDrive,
      connectGoogleDrive,
    }),
    [openPicker, openFilePicker, ingestGoogleDrive, connectGoogleDrive],
  );

  async function beginUpload(files: File[], label: string) {
    setSubmitError(null);
    setStatus({
      state: "running",
      progress: 0,
      folder_label: label,
      documents: files.length,
      documents_done: 0,
      chunks: 0,
      files: [],
      error: null,
    });

    try {
      // `null` overrides become undefined so the form field is omitted and
      // the backend's CHUNK_SIZE / CHUNK_OVERLAP apply (#160).
      await api.ingestUpload(files, label, chunkSize ?? undefined, chunkOverlap ?? undefined);
      startPolling();
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Ingestion failed";
      setSubmitError(message);
      setStatus((s) => ({ ...s, state: "error", error: message }));
    }
  }

  async function handleFolderSelected(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (files.length === 0 || status.state === "running") return;

    const label = folderLabel(files);
    await beginUpload(files, label);
  }

  async function handleFilesSelected(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (files.length === 0 || status.state === "running") return;

    await beginUpload(files, filesLabel(files));
  }

  const running = status.state === "running";
  const { added, failed } = grouped(status.files);
  const fillColour =
    status.state === "error"
      ? "bg-red-500"
      : status.state === "partial"
        ? "bg-amber-500"
        : status.state === "done"
        ? "bg-emerald-500"
        : status.state === "running"
          ? "bg-emerald-500 animate-pulse"
          : "bg-transparent";

  return (
    <div className="space-y-3">
      <input
        ref={folderInputRef}
        type="file"
        multiple
        className="hidden"
        aria-label="Choose folder to ingest"
        onChange={handleFolderSelected}
        // React does not type Chromium's directory picker attributes, so
        // they go in via a spread that skips JSX attribute checking.
        {...{ webkitdirectory: "", directory: "" }}
      />
      <input
        ref={fileInputRef}
        type="file"
        multiple
        className="hidden"
        aria-label="Choose files to ingest"
        onChange={handleFilesSelected}
      />

      {showButton && (
        <div className="grid grid-cols-2 gap-2">
          <button
            type="button"
            onClick={openPicker}
            disabled={running}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {running ? (
              <Loader2 size={16} className="animate-spin" />
            ) : (
              <FolderOpen size={16} />
            )}
            {running ? "Adding" : "Choose Folder"}
          </button>
          <button
            type="button"
            onClick={openFilePicker}
            disabled={running}
            className="flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm font-medium text-neutral-800 hover:border-neutral-500 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {running ? (
              <Loader2 size={16} className="animate-spin" />
            ) : (
              <FileUp size={16} />
            )}
            {running ? "Adding" : "Choose Files"}
          </button>
        </div>
      )}

      {submitError && <p className="text-xs text-red-700">{submitError}</p>}

      {status.state !== "idle" && (
        <div className={dark ? "space-y-3 rounded-lg border border-neutral-800 bg-neutral-900 p-3" : "space-y-3 rounded-lg border border-neutral-200 bg-white p-3"}>
          <div className={dark ? "flex items-center gap-2 text-xs text-neutral-300" : "flex items-center gap-2 text-xs text-neutral-600"}>
            <UploadCloud size={14} />
            <span className="min-w-0 truncate">
              {status.folder_label ?? "Selected folder"}
            </span>
          </div>

          <div className={dark ? "h-2 w-full overflow-hidden rounded-full bg-neutral-800" : "h-2 w-full overflow-hidden rounded-full bg-neutral-200"}>
            <div
              className={`h-full rounded-full transition-all duration-300 ${fillColour}`}
              style={{ width: `${Math.min(100, Math.max(0, status.progress))}%` }}
            />
          </div>

          <div className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>
            {summaryLine(status)}
          </div>
          {/* Job-level error from polling; a start-up error already shows above. */}
          {status.state === "error" && status.error && status.error !== submitError && (
            <p className="text-xs text-red-700">{status.error}</p>
          )}

          <FileResultList title="Added" files={added} tone="success" />
          <FileResultList title="Skipped" files={failed} tone="danger" />
        </div>
      )}
    </div>
  );
});
