/**
 * Folder-ingestion form for the left sidebar.
 *
 * Two input rows:
 *
 *   1. **Absolute path** — text input pre-filled from the
 *      `VITE_DEFAULT_FOLDER` env var (set in `.env`). The browser
 *      file-picker API cannot return absolute paths, so the user must
 *      type or confirm the full path here. The backend passes this
 *      string verbatim to `Path(folder_path)`, which resolves relative
 *      to wherever uvicorn is running.
 *
 *   2. **Source type** — chip selector. Only `local` is enabled in
 *      Phase 1; `drive` / `slack` are disabled with a "coming soon"
 *      tooltip so the affordance exists in the UI before the backend
 *      ships them.
 *
 * After submit, the panel polls `GET /ingest/status` every 1 s and
 * renders a progress bar. The bar's fill colour conveys state at a
 * glance: green-pulse while running, solid green at done, red on
 * error. A safety timeout stops polling after 10 minutes so a hung
 * backend doesn't poll forever.
 */
import { useEffect, useRef, useState } from "react";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { api, ApiError } from "../api/client";
import type { IngestRequest, IngestStatus } from "../api/client";

/** Props for {@link IngestPanel}. */
interface IngestPanelProps {
  /**
   * Fired once when ingestion finishes successfully. The parent uses
   * this to refresh any state that should react to a completed index.
   */
  onIngestComplete?: () => void;
}

/**
 * Narrow `source_type` to its non-undefined union (`"local" |
 * "drive" | "slack"`). The API client marks it optional; the UI
 * always sets it explicitly.
 */
type SourceType = NonNullable<IngestRequest["source_type"]>;

/**
 * Selectable source types. `enabled: false` rows are rendered as
 * disabled chips with a tooltip so the user can see what's coming.
 */
const SOURCE_TYPES: { value: SourceType; label: string; enabled: boolean }[] = [
  { value: "local", label: "Local folder", enabled: true },
  { value: "drive", label: "Google Drive", enabled: false },
  { value: "slack", label: "Slack", enabled: false },
];

/** How often to poll `GET /ingest/status` while a job is running. */
const POLL_INTERVAL_MS = 1000;
/** Safety cap so a hung backend doesn't poll forever. */
const POLL_TIMEOUT_MS = 10 * 60 * 1000;

/** Truncate `s` to at most `n` characters, appending `…` if cut. */
function truncate(s: string, n: number): string {
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

/**
 * Render the ingest panel.
 *
 * Owns its own folder/path/source/status state — the only state that
 * crosses the parent boundary is the `onIngestComplete` callback,
 * which lets the parent refresh data after a successful ingest.
 */
export function IngestPanel({ onIngestComplete }: IngestPanelProps) {
  // The absolute path the user wants to ingest. Pre-filled from the
  // VITE_DEFAULT_FOLDER env var so the app works out-of-the-box with
  // the standard workspace layout; freely editable before each submit.
  const [folderPath, setFolderPath] = useState<string>(
    import.meta.env.VITE_DEFAULT_FOLDER ?? "",
  );
  // Selected source connector.
  const [sourceType, setSourceType] = useState<SourceType>("local");
  // Error from the *initial* POST /ingest call (separate from the
  // polled-status error which lives in `status.error`).
  const [submitError, setSubmitError] = useState<string | null>(null);
  // Mirror of GET /ingest/status. Initialised to the idle shape so the
  // progress-bar block can branch on `state !== "idle"` cleanly.
  const [status, setStatus] = useState<IngestStatus>({
    state: "idle",
    progress: 0,
    documents: 0,
    documents_done: 0,
    chunks: 0,
    error: null,
  });

  // setInterval handle so we can clear it from anywhere. `null` when
  // no poll is currently scheduled.
  const pollRef = useRef<number | null>(null);
  // Wall-clock timestamp when the current poll loop started. Used to
  // enforce POLL_TIMEOUT_MS.
  const pollStartRef = useRef<number>(0);
  // Guard so `onIngestComplete` fires at most once per ingest, even
  // if the poll reads `state === "done"` more than once before the
  // interval clears.
  const completeFiredRef = useRef(false);

  // Unmount cleanup: kill any in-flight poll so we don't setState on
  // an unmounted component (and don't keep polling after the user
  // navigates away).
  useEffect(() => {
    return () => {
      if (pollRef.current !== null) {
        window.clearInterval(pollRef.current);
      }
    };
  }, []);

  /** Clear the active poll interval, if any. Safe to call repeatedly. */
  function stopPolling() {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }

  /**
   * Start a 1-Hz poll of `/ingest/status`. Stops itself when the
   * server reports `done`/`error`, or after `POLL_TIMEOUT_MS`.
   */
  function startPolling() {
    // Clear any previous loop first; double-polling would race on
    // setState and waste backend calls.
    stopPolling();
    pollStartRef.current = Date.now();
    completeFiredRef.current = false;
    pollRef.current = window.setInterval(async () => {
      // Safety cap — surface a synthetic error rather than letting
      // the interval run unbounded.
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
        const s = await api.ingestStatus();
        setStatus(s);
        if (s.state === "done" || s.state === "error") {
          stopPolling();
          // Fire the completion callback exactly once on success.
          if (s.state === "done" && !completeFiredRef.current) {
            completeFiredRef.current = true;
            onIngestComplete?.();
          }
        }
      } catch {
        // Backend hiccups (transient 502 from a reverse proxy, etc.)
        // are normal during a long ingest. Swallow the error and try
        // again on the next tick rather than tearing the loop down.
      }
    }, POLL_INTERVAL_MS);
  }

  /**
   * Submit handler. Validates input, POSTs to /ingest, then hands off
   * to the polling loop. Per-submit errors (the POST itself failing)
   * are surfaced separately from per-poll errors (which come from
   * the backend's reported state).
   */
  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = folderPath.trim();
    // Block double-submits while the previous job is still running.
    if (!trimmed || status.state === "running") return;
    setSubmitError(null);
    // Optimistically flip to running so the progress bar appears
    // immediately, before the network round-trip resolves.
    setStatus({
      state: "running",
      progress: 0,
      documents: 0,
      documents_done: 0,
      chunks: 0,
      error: null,
    });
    try {
      await api.ingest({ folder_path: trimmed, source_type: sourceType });
      startPolling();
    } catch (err) {
      // POST itself failed (network, 4xx). Walk back to idle so the
      // user can retry without a stuck progress bar.
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Ingestion failed";
      setSubmitError(message);
      setStatus((s) => ({ ...s, state: "idle" }));
    }
  }

  const running = status.state === "running";
  // Submit is allowed when the path is non-empty AND no job is
  // currently running.
  const canSubmit = folderPath.trim().length > 0 && !running;

  // Map status state → progress-bar fill colour. `animate-pulse` on
  // the running state gives the bar a subtle shimmer so the user
  // sees activity even between progress updates.
  const fillColour =
    status.state === "error"
      ? "bg-red-500"
      : status.state === "done"
        ? "bg-green-500"
        : status.state === "running"
          ? "bg-green-500 animate-pulse"
          : "bg-transparent";

  return (
    <form
      onSubmit={handleSubmit}
      className="space-y-3 rounded-lg border border-neutral-200 bg-white p-4 shadow-sm"
    >
      <div>
        <label
          htmlFor="folder-path"
          className="mb-1 block text-xs font-medium text-neutral-600"
        >
          Folder path
        </label>
        <input
          id="folder-path"
          type="text"
          value={folderPath}
          onChange={(e) => setFolderPath(e.target.value)}
          placeholder="/absolute/path/to/workspace"
          disabled={running}
          className="w-full rounded-md border border-neutral-300 px-3 py-2 font-mono text-xs focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50"
        />
        {/* Remind the user to use an absolute path — relative paths
            resolve against the backend's CWD, which is rarely what
            the user intends. Set VITE_DEFAULT_FOLDER in .env to avoid
            typing this on every restart. */}
        <p className="mt-1 text-[11px] text-neutral-400">
          Must be an absolute path on the machine running the backend.
          Set <span className="font-mono">VITE_DEFAULT_FOLDER</span> in{" "}
          <span className="font-mono">.env</span> to pre-fill.
        </p>
      </div>

      <div>
        <label className="mb-1 block text-xs font-medium text-neutral-600">
          Source type
        </label>
        <div className="flex flex-wrap gap-2">
          {SOURCE_TYPES.map((opt) => {
            const active = sourceType === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                // `title` doubles as the disabled-chip tooltip — hover
                // surfaces "Coming soon" on the drive/slack options.
                title={opt.enabled ? undefined : "Coming soon"}
                disabled={!opt.enabled || running}
                onClick={() => setSourceType(opt.value)}
                className={
                  active
                    ? "rounded-md border border-neutral-900 bg-neutral-900 px-3 py-1.5 text-xs text-white"
                    : "rounded-md border border-neutral-300 bg-white px-3 py-1.5 text-xs text-neutral-700 hover:border-neutral-400 disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:border-neutral-300"
                }
              >
                {opt.label}
                {!opt.enabled && (
                  <span className="ml-1 text-[10px] text-neutral-400">
                    (soon)
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      <button
        type="submit"
        disabled={!canSubmit}
        className="inline-flex items-center gap-2 rounded-md bg-neutral-900 px-4 py-2 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {running && <Loader2 size={14} className="animate-spin" />}
        {running ? "Ingesting…" : "Ingest"}
      </button>

      {submitError && (
        <p className="text-xs text-red-700">{submitError}</p>
      )}

      {/* Progress block. Hidden while idle so the panel stays compact
          until the user actually kicks off a job. */}
      {status.state !== "idle" && (
        <div className="space-y-1.5">
          {/* Track + fill. Width is clamped to [0, 100] defensively in
              case the backend ever reports an out-of-range progress. */}
          <div className="h-2 w-full overflow-hidden rounded-full bg-neutral-200">
            <div
              className={`h-full rounded-full transition-all duration-300 ${fillColour}`}
              style={{ width: `${Math.min(100, Math.max(0, status.progress))}%` }}
            />
          </div>
          {status.state === "running" && (
            <div className="flex items-center gap-1.5 text-xs text-green-700">
              <Loader2 size={12} className="animate-spin" />
              <span>
                {status.documents_done}/{status.documents || "?"} files
              </span>
            </div>
          )}
          {status.state === "done" && (
            <div className="flex items-center gap-1.5 text-xs text-green-700">
              <CheckCircle2 size={12} />
              <span>
                {status.documents} files · {status.chunks} chunks
              </span>
            </div>
          )}
          {status.state === "error" && (
            <div className="flex items-center gap-1.5 text-xs text-red-700">
              <XCircle size={12} />
              <span>{truncate(status.error ?? "Ingestion failed", 60)}</span>
            </div>
          )}
        </div>
      )}
    </form>
  );
}
