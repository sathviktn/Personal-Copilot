/**
 * "Knowledge base" panel for the sidebar: wiki compile + folder watcher.
 *
 * The controls deliberately stay small: wiki compilation and watcher
 * state are operational actions, not a full file-management surface.
 * Every string here is user-facing, so it names what the controls do —
 * never an internal milestone ("Phase 2" leaked into the UI until #159;
 * `App.test.tsx` now scans the rendered shell for that pattern).
 *
 * Indexed files (#183): when the shell passes `onOpenIndexedFiles`, the
 * panel's first button opens the read-only Indexed files view and shows
 * its one-line summary. The panel already polls `/wiki/status`, so it is
 * also where a finished compile is noticed: `onWikiFinished` fires once
 * each time a compile this panel saw running stops, and the shell uses it
 * to refresh that view (no second poll loop).
 */
import {
  BookOpenText,
  Database,
  Eye,
  EyeOff,
  Link2,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import type { WatcherStatus, WikiStatus } from "../api/client";
import { startSequentialPolling } from "../polling";
import type { ThemeMode } from "./SettingsPage";

const POLL_INTERVAL_MS = 3000;
/** Shown when the wiki/watcher status endpoints can't be reached. */
const STATUS_UNAVAILABLE = "Knowledge base status unavailable";
const GOOGLE_DRIVE_ENABLED = import.meta.env.VITE_ENABLE_GOOGLE_DRIVE === "true";

/** Render a short error/status string without growing the sidebar. */
function compactStatus(error: string | null, fallback: string): string {
  if (!error) return fallback;
  return error.length > 52 ? `${error.slice(0, 51)}…` : error;
}

/** Props for {@link KnowledgeBaseControls}; all optional. */
export interface KnowledgeBaseControlsProps {
  theme?: ThemeMode;
  /** One-line summary under the Indexed files button, e.g. "8 files, …". */
  indexedSummary?: string | null;
  /** Open the Indexed files view; the button is only shown when given. */
  onOpenIndexedFiles?: () => void;
  /** Whether the Indexed files view is showing (`aria-current`). */
  indexedFilesActive?: boolean;
  /** Called once each time a wiki compile seen running has finished. */
  onWikiFinished?: () => void;
}

/** Sidebar widget for watcher and wiki compiler lifecycle controls. */
export function KnowledgeBaseControls({
  theme = "light",
  indexedSummary = null,
  onOpenIndexedFiles,
  indexedFilesActive = false,
  onWikiFinished,
}: KnowledgeBaseControlsProps) {
  const dark = theme === "dark";
  const [wiki, setWiki] = useState<WikiStatus | null>(null);
  const [watcher, setWatcher] = useState<WatcherStatus | null>(null);
  const [busy, setBusy] = useState<"wiki" | "watcher" | "google_drive" | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Last wiki state seen, to spot running -> anything else. Refs: the poll
  // loop below captured the first render, so it must read current values.
  const lastWikiState = useRef<WikiStatus["state"] | null>(null);
  const onWikiFinishedRef = useRef(onWikiFinished);
  useEffect(() => {
    onWikiFinishedRef.current = onWikiFinished;
  });

  /** Store a wiki status and report a compile that just finished. */
  function applyWiki(status: WikiStatus) {
    if (lastWikiState.current === "running" && status.state !== "running") {
      onWikiFinishedRef.current?.();
    }
    lastWikiState.current = status.state;
    setWiki(status);
  }

  async function refresh() {
    try {
      const [wikiStatus, watcherStatus] = await Promise.all([
        api.wikiStatus(),
        api.watcherStatus(),
      ]);
      applyWiki(wikiStatus);
      setWatcher(watcherStatus);
      setError(null);
    } catch {
      setError(STATUS_UNAVAILABLE);
    }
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
          applyWiki(wikiStatus);
          setWatcher(watcherStatus);
          setError(null);
        }
      } catch {
        if (!cancelled) setError(STATUS_UNAVAILABLE);
      }
    }
    const stopPolling = startSequentialPolling(safeRefresh, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      stopPolling();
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
            : "Action failed",
      );
    } finally {
      setBusy(null);
    }
  }

  async function connectGoogleDrive() {
    const popup = window.open("about:blank", "_blank", "noopener,noreferrer");
    if (!popup) {
      setError("Popup blocker blocked the connection window.");
      return;
    }
    setBusy("google_drive");
    setError(null);
    try {
      const { authorization_url } = await api.googleDriveAuthUrl();
      popup.location.href = authorization_url;
    } catch (err) {
      popup.close();
      setError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Google Drive action failed",
      );
    } finally {
      setBusy(null);
    }
  }

  const watcherRunning = watcher?.state === "running";
  const wikiRunning = wiki?.state === "running" || busy === "wiki";

  return (
    <section className={dark ? "space-y-3 rounded-lg border border-neutral-800 bg-neutral-900 p-4 shadow-sm" : "space-y-3 rounded-lg border border-neutral-200 bg-white p-4 shadow-sm"}>
      <div className="flex items-center justify-between">
        <h2 className={dark ? "text-xs font-semibold uppercase text-neutral-400" : "text-xs font-semibold uppercase text-neutral-500"}>
          Knowledge base
        </h2>
        <button
          type="button"
          onClick={refresh}
          title="Refresh status"
          aria-label="Refresh status"
          className={dark ? "rounded-md p-1 text-neutral-400 hover:bg-neutral-800" : "rounded-md p-1 text-neutral-500 hover:bg-neutral-100"}
        >
          <RefreshCw size={14} />
        </button>
      </div>

      <div className="space-y-2">
        {onOpenIndexedFiles && (
          <button
            type="button"
            onClick={onOpenIndexedFiles}
            aria-current={indexedFilesActive ? "page" : undefined}
            className={
              dark
                ? `flex w-full items-start gap-2 rounded-md border px-3 py-2 text-left text-xs text-neutral-100 hover:border-neutral-500 hover:bg-neutral-800 ${indexedFilesActive ? "border-neutral-500 bg-neutral-800" : "border-neutral-700"}`
                : `flex w-full items-start gap-2 rounded-md border px-3 py-2 text-left text-xs text-neutral-800 hover:border-neutral-500 ${indexedFilesActive ? "border-neutral-500 bg-neutral-100" : "border-neutral-300"}`
            }
          >
            <Database size={14} className="mt-0.5 shrink-0" />
            <span className="min-w-0">
              <span className="block font-medium">Indexed files</span>
              {/* A space between the blocks keeps the accessible name readable. */}{" "}
              {indexedSummary && (
                <span className={dark ? "block text-[11px] text-neutral-400" : "block text-[11px] text-neutral-500"}>
                  {indexedSummary}
                </span>
              )}
            </span>
          </button>
        )}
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
        {wiki?.stale === true && !wikiRunning && (
          // #52: with auto-compile off (default), wiki-first answers can lag
          // behind the raw documents; say so right next to the fix.
          <p role="note" className={dark ? "text-[11px] text-amber-400" : "text-[11px] text-amber-700"}>
            {wiki.wiki_updated_at
              ? "Wiki is out of date: documents changed since the last compile."
              : "Wiki not compiled yet: compile to use it for answers."}
          </p>
        )}

        <button
          type="button"
          onClick={() => run(watcherRunning ? "watch-stop" : "watch-start")}
          disabled={busy === "watcher"}
          className={
            dark
              ? "flex w-full items-center justify-center gap-2 rounded-md border border-neutral-700 px-3 py-2 text-xs text-neutral-100 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
              : "flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 px-3 py-2 text-xs text-neutral-800 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
          }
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

        {GOOGLE_DRIVE_ENABLED && (
          <div className={dark ? "space-y-2 rounded-md border border-neutral-800 p-2" : "space-y-2 rounded-md border border-neutral-200 p-2"}>
            <div className="flex items-center justify-between">
              <p className={dark ? "text-[11px] font-medium text-neutral-200" : "text-[11px] font-medium text-neutral-700"}>
                Google Drive
              </p>
            </div>
            <button
              type="button"
              onClick={connectGoogleDrive}
              disabled={busy === "google_drive"}
              className={
                dark
                  ? "flex w-full items-center justify-center gap-2 rounded-md border border-neutral-700 px-2 py-2 text-xs text-neutral-100 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                  : "flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 px-2 py-2 text-xs text-neutral-800 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
              }
            >
              {busy === "google_drive" ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <Link2 size={14} />
              )}
              Connect Google Drive
            </button>
          </div>
        )}
      </div>

      <div className={dark ? "space-y-1 text-[11px] text-neutral-400" : "space-y-1 text-[11px] text-neutral-500"}>
        <p>
          Wiki:{" "}
          <span className={dark ? "font-medium text-neutral-100" : "font-medium text-neutral-700"}>
            {wiki?.state ?? "checking"}
          </span>
          {wiki?.state === "done" && ` · ${wiki.pages} pages`}
        </p>
        <p>
          Watcher:{" "}
          <span className={dark ? "font-medium text-neutral-100" : "font-medium text-neutral-700"}>
            {watcher?.state ?? "checking"}
          </span>
        </p>
        {(error || wiki?.error || watcher?.error) && (
          <p className="text-red-700">
            {compactStatus(error ?? wiki?.error ?? watcher?.error ?? null, "")}
          </p>
        )}
      </div>
    </section>
  );
}
