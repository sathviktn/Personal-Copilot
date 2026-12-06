/**
 * Unlock state for the owner's admin page (#185).
 *
 * The page learns whether it may show itself by asking, not by a public
 * flag: the owner types the admin token, `unlock` probes `GET /admin/stats`
 * with it, and the answer decides. 404 means the server has the admin API
 * off (the routes hide themselves), 401 means the token is wrong; both keep
 * the page locked with wording from `probeErrorMessage`. Until a token is
 * submitted nothing is sent, so opening the page makes no `/admin` call.
 *
 * Token handling (docs/security.md §8): the typed value lives only in this
 * hook's React state, inside the bound client `adminApi(token)` returns. It
 * is never written to `localStorage` or `sessionStorage` (a reload asks
 * again), never put in a URL, and never logged. `lock()` drops it, and any
 * later 401/404 from a section drops it too, so a token rotated or an API
 * switched off on the server re-locks the page instead of failing quietly.
 *
 * The overview also needs two normal routes the page shares with the app:
 * `/sources` (sync state, so actions can be disabled while a sync runs) and
 * `/wiki/status` (fresh or stale). Their failures are tolerated: the page
 * still works without them.
 */
import { useCallback, useMemo, useState } from "react";
import { adminApi } from "../api/admin";
import type { AdminApi, AdminStats } from "../api/admin";
import { ApiError, api } from "../api/client";
import type { SourceSummary, WikiStatus } from "../api/client";
import { probeErrorMessage } from "../adminDisplay";

/** What {@link useAdmin} returns. */
export interface UseAdminResult {
  /** Whether a token was accepted by the probe. */
  unlocked: boolean;
  /** A probe is in flight. */
  checking: boolean;
  /** Why the page is locked (or why the last refresh failed). */
  error: string | null;
  /** Client bound to the accepted token; `null` while locked. */
  admin: AdminApi | null;
  stats: AdminStats | null;
  sources: SourceSummary[];
  wiki: WikiStatus | null;
  /** Probe with a typed token; unlocks on success. */
  unlock: (typed: string) => Promise<void>;
  /** Forget the token and every loaded value. */
  lock: () => void;
  /** Re-read stats, sources and wiki state. */
  refresh: () => Promise<void>;
  /**
   * Turn a failed admin call into page wording. A 401 or 404 also locks the
   * page, because the token or the API itself is no longer valid.
   */
  describeError: (error: unknown) => string;
}

/** `detail` from a FastAPI error body, else a generic line. */
function detailOf(error: unknown): string {
  if (error instanceof ApiError) {
    const body = error.body as { detail?: unknown } | null;
    if (body && typeof body.detail === "string") return body.detail;
    return `The admin API answered with HTTP ${error.status}.`;
  }
  return "Could not reach the backend. Is it running?";
}

/** Unlock, lock and overview data for the admin page. */
export function useAdmin(): UseAdminResult {
  const [token, setToken] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stats, setStats] = useState<AdminStats | null>(null);
  const [sources, setSources] = useState<SourceSummary[]>([]);
  const [wiki, setWiki] = useState<WikiStatus | null>(null);
  const admin = useMemo(() => (token === null ? null : adminApi(token)), [token]);

  const lock = useCallback(() => {
    setToken(null);
    setStats(null);
    setSources([]);
    setWiki(null);
  }, []);

  const describeError = useCallback(
    (failure: unknown) => {
      if (failure instanceof ApiError && (failure.status === 401 || failure.status === 404)) {
        const message = probeErrorMessage(failure);
        lock();
        setError(message);
        return message;
      }
      return detailOf(failure);
    },
    [lock],
  );

  /** The two shared, non-admin reads; failures leave the old values. */
  const loadShared = useCallback(async () => {
    const [sourceList, wikiStatus] = await Promise.allSettled([api.listSources(), api.wikiStatus()]);
    if (sourceList.status === "fulfilled") setSources(sourceList.value.sources);
    if (wikiStatus.status === "fulfilled") setWiki(wikiStatus.value);
  }, []);

  const unlock = useCallback(
    async (typed: string) => {
      const candidate = typed.trim();
      if (!candidate) return;
      setChecking(true);
      setError(null);
      try {
        const probed = adminApi(candidate);
        setStats(await probed.stats());
        setToken(candidate);
        await loadShared();
      } catch (failure) {
        setError(probeErrorMessage(failure));
      } finally {
        setChecking(false);
      }
    },
    [loadShared],
  );

  const refresh = useCallback(async () => {
    if (admin === null) return;
    try {
      setStats(await admin.stats());
      setError(null);
    } catch (failure) {
      setError(describeError(failure));
    }
    await loadShared();
  }, [admin, describeError, loadShared]);

  return {
    unlocked: admin !== null,
    checking,
    error,
    admin,
    stats,
    sources,
    wiki,
    unlock,
    lock,
    refresh,
    describeError,
  };
}
