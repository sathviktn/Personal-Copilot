/**
 * Compact Phase 2 controls for the sidebar.
 *
 * The controls deliberately stay small: wiki compilation and watcher
 * state are operational actions, not a full file-management surface.
 */
import { BookOpenText, Eye, EyeOff, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { WatcherStatus, WikiStatus } from "../api/client";

const POLL_INTERVAL_MS = 3000;

/** Render a short error/status string without growing the sidebar. */
function compactStatus(error: string | null, fallback: string): string {
  if (!error) return fallback;
  return error.length > 52 ? `${error.slice(0, 51)}…` : error;
}

/** Sidebar widget for watcher and wiki compiler lifecycle controls. */
export function Phase2Controls() {
  const [wiki, setWiki] = useState<WikiStatus | null>(null);
  const [watcher, setWatcher] = useState<WatcherStatus | null>(null);
  const [busy, setBusy] = useState<"wiki" | "watcher" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    const [wikiStatus, watcherStatus] = await Promise.all([
      api.wikiStatus(),
      api.watcherStatus(),
    ]);
    setWiki(wikiStatus);
    setWatcher(watcherStatus);
    setError(null);
  }

  useEffect(() => {
    let cancelled = false;
    async function safeRefresh() {
      try {
        const [wikiStatus, watcherStatus] = await Promise.all([
          api.wikiStatus(),
          api.watcherStatus(),
        ]);
        if (!cancelled) {
          setWiki(wikiStatus);
          setWatcher(watcherStatus);
          setError(null);
        }
      } catch {
        if (!cancelled) setError("Phase 2 status unavailable");
      }
    }
    safeRefresh();
    const id = window.setInterval(safeRefresh, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  async function run(action: "compile" | "watch-start" | "watch-stop") {
    setError(null);
    setBusy(action === "compile" ? "wiki" : "watcher");
    try {
      if (action === "compile") await api.compileWiki();
      if (action === "watch-start") await api.startWatcher();
      if (action === "watch-stop") await api.stopWatcher();
      await refresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Phase 2 action failed",
      );
    } finally {
      setBusy(null);
    }
  }

  const watcherRunning = watcher?.state === "running";
  const wikiRunning = wiki?.state === "running" || busy === "wiki";

  return (
    <section className="space-y-3 rounded-lg border border-neutral-200 bg-white p-4 shadow-sm">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase text-neutral-500">
          Phase 2
        </h2>
        <button
          type="button"
          onClick={refresh}
          title="Refresh Phase 2 status"
          className="rounded-md p-1 text-neutral-500 hover:bg-neutral-100"
        >
          <RefreshCw size={14} />
        </button>
      </div>

      <div className="space-y-2">
        <button
          type="button"
          onClick={() => run("compile")}
          disabled={wikiRunning}
          className="flex w-full items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-xs text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {wikiRunning ? (
            <Loader2 size={14} className="animate-spin" />
          ) : (
            <BookOpenText size={14} />
          )}
          {wikiRunning ? "Compiling wiki…" : "Compile wiki"}
        </button>

        <button
          type="button"
          onClick={() => run(watcherRunning ? "watch-stop" : "watch-start")}
          disabled={busy === "watcher"}
          className="flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 px-3 py-2 text-xs text-neutral-800 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy === "watcher" ? (
            <Loader2 size={14} className="animate-spin" />
          ) : watcherRunning ? (
            <EyeOff size={14} />
          ) : (
            <Eye size={14} />
          )}
          {watcherRunning ? "Stop watcher" : "Start watcher"}
        </button>
      </div>

      <div className="space-y-1 text-[11px] text-neutral-500">
        <p>
          Wiki:{" "}
          <span className="font-medium text-neutral-700">
            {wiki?.state ?? "checking"}
          </span>
          {wiki?.state === "done" && ` · ${wiki.pages} pages`}
        </p>
        <p>
          Watcher:{" "}
          <span className="font-medium text-neutral-700">
            {watcher?.state ?? "checking"}
          </span>
        </p>
        {(error || wiki?.error || watcher?.error) && (
          <p className="text-red-700">
            {compactStatus(error ?? wiki?.error ?? watcher?.error, "")}
          </p>
        )}
      </div>
    </section>
  );
}
