/**
 * Status strip along the bottom of the app (design pass, "Index" direction).
 *
 * One line that keeps the local-first promise in view on every screen: the
 * state of the local services, the chat and embedding models in use, the
 * size of the index, and "Runs on this machine". Wording comes from
 * `statusDisplay.ts`; this component only lays it out.
 *
 * Load-bearing decisions:
 *   - **Not a live region.** The sidebar's `HealthDot` already announces the
 *     service state; repeating it here would double every announcement, so
 *     the strip is plain text inside a labelled `<footer>`.
 *   - **Narrow screens keep the essentials.** At phone width only the state
 *     and the index size show; models appear from `md`, the closing note
 *     from `lg`, so the strip never overflows at 375 px.
 */
import type { HealthResponse, KnowledgeSummary } from "../api/client";
import { statusStrip, type LocalState } from "../statusDisplay";
import { cx } from "./ui/styles";

/** Props for {@link StatusBar}. */
export interface StatusBarProps {
  /** Latest `/health` body, or null while the first probe is pending. */
  health: HealthResponse | null;
  /** Knowledge summary, or null while unknown. */
  summary: KnowledgeSummary | null;
}

const DOT: Record<LocalState, string> = {
  checking: "bg-border-strong",
  ok: "bg-success",
  degraded: "bg-warning",
  down: "bg-danger",
};

const LABEL_TONE: Record<LocalState, string> = {
  checking: "text-text-muted",
  ok: "text-success",
  degraded: "text-warning",
  down: "text-danger",
};

/** One "Name value" pair; the value is set in mono. */
function Item({ name, value, className }: { name: string; value: string; className?: string }) {
  return (
    <span className={cx("min-w-0 truncate", className)}>
      {name} <span className="font-mono text-text">{value}</span>
    </span>
  );
}

/** The status strip. */
export function StatusBar({ health, summary }: StatusBarProps) {
  const strip = statusStrip(health, summary);
  return (
    <footer
      aria-label="Status"
      className="flex h-7 shrink-0 items-center gap-4 overflow-hidden border-t border-border bg-surface-sunken px-3 text-[11px] text-text-muted"
    >
      <span className={cx("inline-flex shrink-0 items-center gap-1.5 font-medium", LABEL_TONE[strip.state])}>
        <span className={cx("h-1.5 w-1.5 rounded-full", DOT[strip.state])} aria-hidden="true" />
        {strip.label}
      </span>
      {strip.chatModel && <Item name="Model" value={strip.chatModel} className="hidden md:inline" />}
      {strip.embeddingModel && <Item name="Embeddings" value={strip.embeddingModel} className="hidden lg:inline" />}
      {strip.index && <Item name="Index" value={strip.index} />}
      <span className="ml-auto hidden shrink-0 lg:inline">Runs on this machine</span>
    </footer>
  );
}
