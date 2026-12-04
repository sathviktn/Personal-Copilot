/**
 * One read for an admin page section (#185): load on mount, reload on
 * demand, and turn failures into wording through the page's describer.
 *
 * Each section of the admin page reads one or two routes and nothing else
 * shares that data, so a tiny per-section hook keeps the sections
 * independent: opening Traces does not load Conversations. The describer is
 * `useAdmin().describeError`, which also re-locks the page on a 401/404.
 *
 * `load` must be stable (wrap it in `useCallback`); a new `load` starts a
 * new read. Answers that arrive after unmount or after a newer read are
 * dropped, so a slow trace never overwrites the one the owner opened next.
 */
import { useCallback, useEffect, useState } from "react";

/** What {@link useAdminQuery} returns. */
export interface AdminQuery<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  /** Read again, keeping the current data on screen until it answers. */
  reload: () => void;
}

/** Load `load()` once, and again whenever `reload` is called. */
export function useAdminQuery<T>(
  load: () => Promise<T>,
  describeError: (error: unknown) => string,
): AdminQuery<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let current = true;
    load()
      .then((value) => {
        if (!current) return;
        setData(value);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (current) setError(describeError(failure));
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [load, describeError, version]);

  const reload = useCallback(() => {
    setLoading(true);
    setVersion((n) => n + 1);
  }, []);

  return { data, error, loading, reload };
}
