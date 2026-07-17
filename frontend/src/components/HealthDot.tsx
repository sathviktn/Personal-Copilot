/**
 * Coloured sidebar dot summarising backend dependency health.
 *
 * Consumes the `HealthResponse` produced by `hooks/useHealth.ts`: grey while
 * the first probe is in flight, green when both Ollama and the database are
 * up, amber when exactly one is down but the API answered, red otherwise.
 */
import type { HealthResponse } from "../api/client";

/**
 * Coloured dot in the sidebar header indicating dependency health.
 */
export function HealthDot({ health }: { health: HealthResponse | null }) {
  const ok = health?.ollama === true && health?.db === true;
  const partial =
    health !== null && health.status === "ok" && health.ollama !== health.db;
  const colour = !health
    ? "bg-neutral-300"
    : ok
      ? "bg-emerald-500"
      : partial
        ? "bg-amber-500"
        : "bg-red-500";
  const tooltip = !health
    ? "Checking"
    : `Ollama ${health.ollama ? "ok" : "down"} DB ${health.db ? "ok" : "down"}`;
  return (
    <span
      title={tooltip}
      className={`inline-block h-2.5 w-2.5 rounded-full ${colour}`}
      aria-label={tooltip}
    />
  );
}
