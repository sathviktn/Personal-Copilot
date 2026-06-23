/**
 * Shared async polling utilities for local backend status probes.
 *
 * Vite screens poll FastAPI endpoints that can pause behind Ollama, pgvector, or
 * filesystem work. This helper schedules the next tick only after the current
 * async callback settles, preventing overlapping requests on slow machines.
 */

/** Stop function returned by `startSequentialPolling`. */
export type StopPolling = () => void;

/**
 * Run an async callback immediately, then repeat sequentially after each delay.
 *
 * Args:
 *   poll: Async operation to run. Errors are handled by the caller so UI state
 *     can stay component-specific.
 *   intervalMs: Delay after each settled poll before starting the next one.
 *
 * Returns:
 *   A cancellation callback that clears pending timers and suppresses reschedule.
 */
export function startSequentialPolling(
  poll: () => Promise<void>,
  intervalMs: number,
): StopPolling {
  let cancelled = false;
  let timeoutId: number | undefined;

  async function tick() {
    try {
      await poll();
    } catch (err) {
      console.error("Polling tick failed:", err);
    } finally {
      if (!cancelled) {
        timeoutId = window.setTimeout(tick, intervalMs);
      }
    }
  }

  void tick();

  return () => {
    cancelled = true;
    if (timeoutId !== undefined) {
      window.clearTimeout(timeoutId);
    }
  };
}
