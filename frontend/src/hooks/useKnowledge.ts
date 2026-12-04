/**
 * Indexed files hook (#183): what the knowledge base holds, read-only.
 *
 * Owns the summary, the file list and the passages of the one open file,
 * read from `/knowledge/*`. Load-bearing decisions:
 *
 * - **No polling.** The list changes only when an ingest, a source sync, a
 *   source removal or a wiki compile finishes, and the shell already knows
 *   each of those moments (`IngestPanel`'s completion callback, `useSources`'
 *   finished/removed hooks, `KnowledgeBaseControls`' compile watch). It calls
 *   `refresh` then, and again whenever the view is opened, so the view is
 *   never stale for long and the backend is never asked every few seconds.
 * - **Stable `refresh`.** It reads the open file from a ref, so its identity
 *   never changes; `useSources` captures it once in its poll loop.
 * - **Late answers are dropped.** Every open/close/refresh starts a new
 *   "generation"; a passages page that arrives for an older generation (the
 *   user opened another file, or a refresh restarted this one) is ignored,
 *   so a slow page can never land in the wrong file or be appended twice.
 * - **Refresh keeps the user in place when it can.** An open file that is
 *   still indexed reloads from its first page (its text may have changed);
 *   one that is gone (deleted and re-synced, #175) closes.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, knowledgeApi } from "../api/client";
import type { KnowledgeFile, KnowledgePassage, KnowledgeSummary } from "../api/client";

/** Passages fetched per page ("Load more" asks for the next this many). */
export const PASSAGES_PAGE_SIZE = 20;
const LOAD_ERROR = "Could not load indexed files";
const PASSAGES_ERROR = "Could not load passages";

/** Everything the Indexed files panel renders, plus its actions. */
export interface UseKnowledgeResult {
  /** Counts and wiki state; null until the first successful load. */
  summary: KnowledgeSummary | null;
  files: KnowledgeFile[];
  /** True until the first load settles (success or error). */
  loading: boolean;
  error: string | null;
  /** Path of the open file, or null while the list is showing. */
  selected: string | null;
  /** Passages of the open file loaded so far, in reading order. */
  passages: KnowledgePassage[];
  /** Every passage of the open file, loaded or not. */
  passagesTotal: number;
  passagesLoading: boolean;
  passagesError: string | null;
  /** Whether "Load more" has anything left to fetch. */
  hasMore: boolean;
  /** Re-read summary and list (and the open file's first page). Stable. */
  refresh: () => Promise<void>;
  openFile: (filePath: string) => Promise<void>;
  closeFile: () => void;
  loadMore: () => Promise<void>;
}

/** Summary and file list, fetched together. */
function fetchIndex() {
  return Promise.all([knowledgeApi.summary(), knowledgeApi.listFiles()]);
}

/** FastAPI's `detail` when there is one, else `fallback`. */
function messageOf(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

/** Own the Indexed files view: summary, list, and one file's passages. */
export function useKnowledge(): UseKnowledgeResult {
  const [summary, setSummary] = useState<KnowledgeSummary | null>(null);
  const [files, setFiles] = useState<KnowledgeFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [passages, setPassages] = useState<KnowledgePassage[]>([]);
  const [passagesTotal, setPassagesTotal] = useState(0);
  const [passagesLoading, setPassagesLoading] = useState(false);
  const [passagesError, setPassagesError] = useState<string | null>(null);
  // Refs, not state: async callbacks must see the *current* open file and
  // generation, not the values captured when they started.
  const selectedRef = useRef<string | null>(null);
  const generationRef = useRef(0);

  /** Fetch one page; append it unless a newer open/close/refresh happened. */
  const loadPage = useCallback(async (filePath: string, offset: number) => {
    const generation = generationRef.current;
    const current = () => generationRef.current === generation;
    setPassagesLoading(true);
    setPassagesError(null);
    try {
      const page = await knowledgeApi.passages(filePath, offset, PASSAGES_PAGE_SIZE);
      if (!current()) return;
      setPassages((prev) => (offset === 0 ? page.passages : [...prev, ...page.passages]));
      setPassagesTotal(page.total);
    } catch (err) {
      if (current()) setPassagesError(messageOf(err, PASSAGES_ERROR));
    } finally {
      if (current()) setPassagesLoading(false);
    }
  }, []);

  /** Show `filePath` (or the list, for null) with nothing loaded yet. */
  const select = useCallback((filePath: string | null) => {
    generationRef.current += 1;
    selectedRef.current = filePath;
    setSelected(filePath);
    setPassages([]);
    setPassagesTotal(0);
    setPassagesError(null);
    setPassagesLoading(false);
  }, []);

  const openFile = useCallback(
    async (filePath: string) => {
      select(filePath);
      await loadPage(filePath, 0);
    },
    [select, loadPage],
  );

  const closeFile = useCallback(() => select(null), [select]);

  const refresh = useCallback(async () => {
    try {
      const [nextSummary, list] = await fetchIndex();
      setSummary(nextSummary);
      setFiles(list.files);
      setError(null);
      const open = selectedRef.current;
      if (open === null) return;
      if (list.files.some((file) => file.file_path === open)) await openFile(open);
      else select(null);
    } catch {
      setError(LOAD_ERROR);
    } finally {
      setLoading(false);
    }
  }, [openFile, select]);

  // First load on mount. Nothing is open yet, so this is the list half of
  // `refresh`, written as callbacks (state is set when the answer arrives).
  useEffect(() => {
    let cancelled = false;
    fetchIndex()
      .then(([nextSummary, list]) => {
        if (cancelled) return;
        setSummary(nextSummary);
        setFiles(list.files);
        setError(null);
      })
      .catch(() => {
        if (!cancelled) setError(LOAD_ERROR);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const hasMore = selected !== null && passages.length < passagesTotal;

  async function loadMore() {
    if (selected === null || !hasMore || passagesLoading) return;
    await loadPage(selected, passages.length);
  }

  return {
    summary,
    files,
    loading,
    error,
    selected,
    passages,
    passagesTotal,
    passagesLoading,
    passagesError,
    hasMore,
    refresh,
    openFile,
    closeFile,
    loadMore,
  };
}
