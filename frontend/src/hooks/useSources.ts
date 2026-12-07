/**
 * Multi-source dashboard hook.
 *
 * Owns the connected-sources list, add/sync/delete actions, and polling.
 * The load-bearing behaviour is the toast trigger: it fires exactly once
 * per source, the moment that source's status transitions away from
 * "syncing" (to "done" or "error") — not on every poll tick, and not for
 * sources that were already done before this hook ever saw them. A ref
 * of previously-seen statuses (not state) drives this so re-renders don't
 * reset the comparison.
 *
 * The same "just finished" moment, and a successful removal, are reported
 * through the optional `onIndexChanged` callback (#183): both change what
 * is indexed, so the shell refreshes the Indexed files view then instead of
 * polling it. A failed sync counts too, since reconciliation may already
 * have removed deleted files before the error.
 *
 * Polling (#256): every 2 s only while some source is syncing, otherwise
 * every 30 s, and not while the tab is hidden. The list is fetched once on
 * load (the shared poller defers its first tick, so StrictMode's double
 * mount does not fetch twice). Add and Sync wake the poller, so the new
 * "syncing" row and the fast cadence start at once.
 */
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type {
  GoogleDriveSourceConfig,
  LocalSourceConfig,
  SourceSummary,
} from "../api/client";
import { IDLE_POLL_INTERVAL_MS, startSequentialPolling } from "../polling";
import type { StopPolling } from "../polling";
import { countOf, errorMessage } from "../text";
import type { Toast } from "./useToasts";

/** Poll interval while at least one source is syncing. */
const SYNCING_POLL_INTERVAL_MS = 2000;

/** Narrow interface returned by `useSources`. */
export interface UseSourcesResult {
  sources: SourceSummary[];
  loading: boolean;
  error: string | null;
  /** Re-fetch the list once; also what the poll loop calls internally. */
  refresh: () => Promise<void>;
  addSource: (
    label: string,
    source: LocalSourceConfig | GoogleDriveSourceConfig,
  ) => Promise<void>;
  syncSource: (id: string) => Promise<void>;
  deleteSource: (id: string) => Promise<void>;
}

/**
 * Own the Sources dashboard: list, add, sync, delete, and done/error toasts.
 *
 * Args:
 *   pushToast: Shows the done/error toast.
 *   onIndexChanged: Called when a sync finishes or a source is removed.
 */
export function useSources(
  pushToast: (message: string, tone?: Toast["tone"]) => void,
  onIndexChanged?: () => void,
): UseSourcesResult {
  const [sources, setSources] = useState<SourceSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Ref, not state: must survive across polls without itself triggering a
  // re-render, and must reflect the very latest snapshot synchronously.
  const previousStatuses = useRef(new Map<string, SourceSummary["status"]>());
  // Read by the poller after each tick to pick the next interval.
  const anySyncing = useRef(false);
  const poller = useRef<StopPolling | null>(null);
  // Latest callback, read by the poll loop that captured the first render.
  const onIndexChangedRef = useRef(onIndexChanged);
  useEffect(() => {
    onIndexChangedRef.current = onIndexChanged;
  });

  async function refresh() {
    try {
      const { sources: rows } = await api.listSources();
      let finished = false;
      for (const row of rows) {
        const previous = previousStatuses.current.get(row.id);
        const justFinished =
          previous === "syncing" &&
          (row.status === "done" || row.status === "error");
        if (justFinished) {
          finished = true;
          pushToast(
            row.status === "done"
              ? `"${row.label}" finished syncing (${countOf(row.documents, "file")}, ${countOf(row.chunks, "chunk")}).`
              : `"${row.label}" failed to sync: ${row.error ?? "unknown error"}`,
            row.status === "done" ? "success" : "error",
          );
        }
        previousStatuses.current.set(row.id, row.status);
      }
      anySyncing.current = rows.some((row) => row.status === "syncing");
      setSources(rows);
      setError(null);
      if (finished) onIndexChangedRef.current?.();
    } catch {
      setError("Could not load sources");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    const stop = startSequentialPolling(refresh, () =>
      anySyncing.current ? SYNCING_POLL_INTERVAL_MS : IDLE_POLL_INTERVAL_MS,
    );
    poller.current = stop;
    return () => {
      poller.current = null;
      stop();
    };
    // Runs once on mount; refresh is stable in the sense that matters here
    // (pushToast identity changes don't need to restart the poll loop).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function addSource(
    label: string,
    source: LocalSourceConfig | GoogleDriveSourceConfig,
  ) {
    try {
      await api.createSource({ label, source });
      // Poll now (and fast while it syncs) instead of at the idle tick.
      poller.current?.wake();
    } catch (err) {
      setError(errorMessage(err, "Could not add source"));
    }
  }

  async function syncSource(id: string) {
    try {
      await api.syncSource(id);
      poller.current?.wake();
    } catch (err) {
      setError(errorMessage(err, "Could not sync source"));
    }
  }

  async function deleteSource(id: string) {
    try {
      await api.deleteSource(id);
      previousStatuses.current.delete(id);
      setSources((prev) => prev.filter((source) => source.id !== id));
      // Removing a source drops its chunks and wiki pages (#175).
      onIndexChangedRef.current?.();
    } catch (err) {
      setError(errorMessage(err, "Could not delete source"));
    }
  }

  return { sources, loading, error, refresh, addSource, syncSource, deleteSource };
}
