/**
 * Coloured sidebar dot summarising backend dependency health.
 *
 * Consumes the `HealthResponse` produced by `hooks/useHealth.ts`: grey while
 * the first probe is in flight, green when both Ollama and the database are
 * up, amber when exactly one is down — or, since #32, when the backend
 * reports `degraded` (hybrid search fell back to vector-only, or a background
 * job failed recently) — and red when both are down. The tooltip / accessible
 * label spells out which of those it is.
 */
import type { HealthResponse } from "../api/client";

/** Visual state of the dot; exposed as `data-state` for tests and styling. */
type DotState = "checking" | "ok" | "degraded" | "down";

const COLOURS: Record<DotState, string> = {
  checking: "bg-border-strong", // neutral grey from the theme while the first probe runs
  ok: "bg-success",
  degraded: "bg-warning",
  down: "bg-danger",
};

/** Reduce a health body to one dot state (both deps down always wins). */
function dotState(health: HealthResponse | null): DotState {
  if (!health) return "checking";
  if (!health.ollama && !health.db) return "down";
  if (!health.ollama || !health.db || health.degraded === true) return "degraded";
  return "ok";
}

/** Human summary: dependency status plus any degraded-state detail. */
function describe(health: HealthResponse | null): string {
  if (!health) return "Checking";
  const parts = [`Ollama ${health.ollama ? "ok" : "down"} DB ${health.db ? "ok" : "down"}`];
  if (health.hybrid_search === "degraded") {
    const why = health.hybrid_search_error ? `: ${health.hybrid_search_error}` : "";
    parts.push(`Hybrid search degraded (vector-only)${why}`);
  }
  const last = health.last_background_error;
  if (last) {
    parts.push(`Last background error (${last.source}): ${last.message} at ${last.at}`);
  }
  return parts.join(" · ");
}

/**
 * Coloured dot in the sidebar header indicating dependency health.
 */
export function HealthDot({ health }: { health: HealthResponse | null }) {
  const state = dotState(health);
  const label = describe(health);
  return (
    <span
      role="status"
      data-state={state}
      title={label}
      className={`inline-block h-2.5 w-2.5 rounded-full ${COLOURS[state]}`}
      aria-label={label}
    />
  );
}
