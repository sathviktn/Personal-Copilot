/**
 * Pure helpers for the status strip at the bottom of the app (design pass,
 * "Index" direction).
 *
 * The strip keeps the product's promise visible on every screen: answers come
 * from local models over a local index. It reads only what the app already
 * has (`GET /health` and the knowledge summary), so it adds no request.
 * Wording is kept apart from `StatusBar.tsx` so it can be tested without
 * rendering.
 */
import type { HealthResponse, KnowledgeSummary } from "./api/client";
import { pluralise } from "./text";

/** Overall state of the local services, as the strip shows it. */
export type LocalState = "checking" | "ok" | "degraded" | "down";

/** What the strip shows, already worded. */
export interface StatusStrip {
  state: LocalState;
  /** Short label beside the dot ("Local", "Checking", ...). */
  label: string;
  /** Configured chat model name, or null when the backend does not report it. */
  chatModel: string | null;
  /** Configured embedding model name, or null when unknown. */
  embeddingModel: string | null;
  /** Index size ("2 files, 39 passages", "empty"), or null while unknown. */
  index: string | null;
}

/** Same reduction as the sidebar's health dot: both services down is "down". */
function localState(health: HealthResponse | null): LocalState {
  if (!health) return "checking";
  if (!health.ollama && !health.db) return "down";
  if (!health.ollama || !health.db || health.degraded === true) return "degraded";
  return "ok";
}

const LABELS: Record<LocalState, string> = {
  checking: "Checking",
  ok: "Local",
  degraded: "Local, degraded",
  down: "Services down",
};

/** "1 file" / "39 passages". */
function countOf(count: number, noun: string): string {
  return `${count.toLocaleString("en-AU")} ${pluralise(count, noun)}`;
}

/** Word the strip from the latest health probe and knowledge summary. */
export function statusStrip(health: HealthResponse | null, summary: KnowledgeSummary | null): StatusStrip {
  const state = localState(health);
  const model = (role: "chat" | "embedding") => health?.models?.find((m) => m.role === role)?.name ?? null;
  let index: string | null = null;
  if (summary) {
    index = summary.files === 0 ? "empty" : `${countOf(summary.files, "file")}, ${countOf(summary.passages, "passage")}`;
  }
  return { state, label: LABELS[state], chatModel: model("chat"), embeddingModel: model("embedding"), index };
}
