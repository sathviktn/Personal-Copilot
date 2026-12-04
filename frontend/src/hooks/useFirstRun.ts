/**
 * Whether the first-run guide (#207) shows in the empty chat area.
 *
 * "First run" is derived from data the shell already loads, with no new
 * backend state: the knowledge summary from `useKnowledge` (#183) and
 * whether any chat has messages. Load-bearing decisions:
 *
 * - **Decided once the summary loads.** The guide starts only if the first
 *   summary shows zero indexed files and no chat has messages. An existing
 *   user (files or chats already there) never sees it, and nothing flashes
 *   while the summary is still loading.
 * - **Indexing does not cut it short.** Once started, it stays through
 *   step 3 (ask a first question) after a source is indexed, and leaves
 *   when the first message makes a chat. The finished run is recorded as
 *   soon as a file is indexed, so a reload after that never shows it again.
 * - **Backend down counts as "maybe first run".** If the summary failed to
 *   load, the guide shows without being latched: its readiness step is the
 *   most useful thing on screen then. If the index turns out non-empty when
 *   the backend comes back, it hides.
 * - **Remembered like `useSidebarCollapsed`.** A dismissal or a finished
 *   run is the JSON value `true` under `copilot_first_run_done`; anything
 *   else reads as "not done", and storage failures only lose the memory.
 *
 * Phases move only forward (`waiting` → `guiding` | `skip`); the move is a
 * guarded state update during render (React's "adjust state when props
 * change" pattern), so there is no extra effect pass and no flicker.
 */
import { useEffect, useState } from "react";
import type { KnowledgeSummary } from "../api/client";

/** `localStorage` key holding the JSON boolean "first run done or dismissed". */
export const FIRST_RUN_STORAGE_NAME = "copilot_first_run_done";

/** What the shell knows that decides whether this is a first run. */
export interface FirstRunInput {
  /** True until the first knowledge summary load settles. */
  knowledgeLoading: boolean;
  /** Indexed-files summary; null until loaded or when loading failed. */
  summary: KnowledgeSummary | null;
  /** Error from the last summary load, if any. */
  knowledgeError: string | null;
  /** Whether any conversation has at least one message. */
  hasChats: boolean;
}

/** What {@link useFirstRun} returns. */
export interface FirstRunState {
  /** Render the guide in place of the empty chat state. */
  visible: boolean;
  /** Hide the guide now and for good. */
  dismiss: () => void;
}

/** Read the stored flag; only the JSON value `true` means done. */
function loadDone(): boolean {
  try {
    return JSON.parse(localStorage.getItem(FIRST_RUN_STORAGE_NAME) ?? "false") === true;
  } catch {
    /* corrupt value: treat as not done */
    return false;
  }
}

/** Persist "done"; a failed write (quota, private mode) is ignored. */
function saveDone() {
  try {
    localStorage.setItem(FIRST_RUN_STORAGE_NAME, "true");
  } catch {
    /* the guide just may show again after a reload */
  }
}

/**
 * Decide whether the first-run guide is visible.
 *
 * Args:
 *   input: Knowledge summary state and whether chats exist.
 *
 * Returns:
 *   Visibility and a dismiss action that persists.
 */
export function useFirstRun(input: FirstRunInput): FirstRunState {
  const { knowledgeLoading, summary, knowledgeError, hasChats } = input;
  const [phase, setPhase] = useState<"waiting" | "guiding" | "skip">(() =>
    loadDone() ? "skip" : "waiting",
  );

  // First loaded summary decides: empty and no chats starts the guide.
  if (phase === "waiting" && summary !== null) {
    setPhase(summary.files === 0 && !hasChats ? "guiding" : "skip");
  }

  const indexed = (summary?.files ?? 0) > 0;
  useEffect(() => {
    // Storage only, no state: an index or a chat means the first run is over.
    if (indexed || hasChats) saveDone();
  }, [indexed, hasChats]);

  const backendUnknown =
    phase === "waiting" && summary === null && !knowledgeLoading && knowledgeError !== null;

  function dismiss() {
    setPhase("skip");
    saveDone();
  }

  return {
    visible: !hasChats && (phase === "guiding" || backendUnknown),
    dismiss,
  };
}
