/**
 * Dependency-health polling hook.
 *
 * Probes the backend `/health` endpoint on mount and every 30 seconds so the
 * sidebar `HealthDot` can reflect Ollama and pgvector availability. A failed
 * probe is normalised to a synthetic "down" response rather than surfacing an
 * error, because health is advisory UI only — the rest of the app keeps
 * working and reports its own request errors.
 *
 * Since #256 the probe runs on the shared sequential poller (`polling.ts`):
 * one request under StrictMode's double mount, none while the tab is hidden,
 * and one as soon as it is shown again. `/health` also carries the
 * `features` flags the shell reads to skip Gmail and Drive requests.
 */
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { HealthResponse } from "../api/client";
import { IDLE_POLL_INTERVAL_MS, startSequentialPolling } from "../polling";

/** How often to re-probe `/health`: the shared idle cadence (30 s). */
const HEALTH_INTERVAL_MS = IDLE_POLL_INTERVAL_MS;

/**
 * Poll backend health for the lifetime of the component.
 *
 * Returns:
 *   The latest `HealthResponse`, or `null` while the first probe is in
 *   flight.
 */
export function useHealth(): HealthResponse | null {
  const [health, setHealth] = useState<HealthResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function probe() {
      try {
        const h = await api.health();
        if (!cancelled) setHealth(h);
      } catch {
        // Network failure means the backend itself is unreachable; report
        // everything as down instead of leaving a stale "ok" dot.
        if (!cancelled) {
          setHealth({ status: "down", version: "?", ollama: false, db: false });
        }
      }
    }
    const stop = startSequentialPolling(probe, HEALTH_INTERVAL_MS);
    return () => {
      cancelled = true;
      stop();
    };
  }, []);

  return health;
}
