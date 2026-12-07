/**
 * Shared async polling for local backend status probes.
 *
 * Vite screens poll FastAPI endpoints that can pause behind Ollama, pgvector, or
 * filesystem work. Load-bearing decisions:
 *
 * - **Sequential.** The next tick is scheduled only after the current async
 *   callback settles, so a slow backend never gets overlapping requests.
 * - **Fast only while busy (#256).** The interval may be a function, read
 *   after every tick, so a poller can run every 2–3 s while a job runs and
 *   every {@link IDLE_POLL_INTERVAL_MS} when idle. An idle page used to make
 *   about one request a second.
 * - **Quiet while hidden (#256).** No poll runs while the tab is hidden;
 *   showing it again polls once at once, then the rhythm resumes.
 * - **First tick deferred by one macrotask.** React StrictMode mounts,
 *   unmounts and remounts in development; a deferred first tick is cancelled
 *   by that unmount, so a page load makes one request, not two.
 * - **`wake()`.** A user action that starts a job (a sync, a compile) polls
 *   at once instead of waiting out a 30 s idle interval.
 */

/** How often an idle poller asks; a change made elsewhere shows within this. */
export const IDLE_POLL_INTERVAL_MS = 30_000;

/** A fixed delay, or a function read after each tick (e.g. busy ? fast : idle). */
export type PollInterval = number | (() => number);

/** Stops polling when called; `wake()` polls now instead of at the next tick. */
export type StopPolling = (() => void) & { wake: () => void };

/**
 * Poll `poll` sequentially until stopped.
 *
 * Args:
 *   poll: Async operation to run. Errors are handled by the caller so UI state
 *     can stay component-specific; a rejection is logged and polling goes on.
 *   interval: Delay after each settled poll before starting the next one.
 *
 * Returns:
 *   A stop callback (also clears the pending timer and the visibility
 *   listener) carrying `wake()`.
 */
export function startSequentialPolling(
  poll: () => Promise<void>,
  interval: PollInterval,
): StopPolling {
  let cancelled = false;
  let inFlight = false;
  // A wake() that arrived mid-poll: run once more as soon as it settles.
  let rerun = false;
  // Hidden tab: the loop stopped scheduling and waits for visibilitychange.
  let paused = false;
  let timeoutId: number | undefined;

  const delay = () => (typeof interval === "function" ? interval() : interval);

  function schedule(ms: number) {
    if (cancelled) return;
    window.clearTimeout(timeoutId);
    timeoutId = window.setTimeout(tick, ms);
  }

  async function tick() {
    timeoutId = undefined;
    if (cancelled) return;
    if (document.visibilityState === "hidden") {
      paused = true;
      return;
    }
    inFlight = true;
    try {
      await poll();
    } catch (err) {
      console.error("Polling tick failed:", err);
    } finally {
      inFlight = false;
      if (rerun) {
        rerun = false;
        schedule(0);
      } else {
        schedule(delay());
      }
    }
  }

  function onVisibilityChange() {
    if (document.visibilityState !== "hidden" && paused) {
      paused = false;
      schedule(0);
    }
  }

  document.addEventListener("visibilitychange", onVisibilityChange);
  schedule(0);

  const stop = () => {
    cancelled = true;
    window.clearTimeout(timeoutId);
    document.removeEventListener("visibilitychange", onVisibilityChange);
  };
  return Object.assign(stop, {
    wake() {
      if (cancelled) return;
      if (inFlight) rerun = true;
      else if (!paused) schedule(0);
    },
  });
}
