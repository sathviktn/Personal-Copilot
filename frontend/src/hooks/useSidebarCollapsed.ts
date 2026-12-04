/**
 * Collapsed/expanded state of the left sidebar on wide screens (#186).
 *
 * From Tailwind's `lg` breakpoint up the sidebar is a static column that the
 * user can shrink to a slim icon rail, like the Claude app's. Below `lg` it is
 * the #159 drawer, which always opens in full, so collapsing does not apply
 * there. Load-bearing decisions:
 *
 * - **Persisted, tolerant.** The choice lives in `localStorage` under
 *   `copilot_sidebar_collapsed` (same `copilot_` prefix as `useSettings`).
 *   Only the exact JSON value `true` means collapsed; a missing, corrupt or
 *   other stored value reads as expanded, and a failed write (quota, private
 *   mode) still changes the in-memory state.
 * - **The breakpoint is read in JS, not only in CSS.** The collapsed rail
 *   renders different content (no chat list, Knowledge base controls
 *   unmounted), so the shell must know which layout applies. `matchMedia` is
 *   subscribed through `useSyncExternalStore`, so a window resize across
 *   `lg` re-renders immediately and the stored choice is kept for when the
 *   window is wide again. No `matchMedia` (jsdom) counts as narrow.
 */
import { useState, useSyncExternalStore } from "react";

/** `localStorage` key holding the JSON boolean choice. */
const STORAGE_NAME = "copilot_sidebar_collapsed";

/**
 * Media query for Tailwind's default `lg` breakpoint (64rem = 1024 px). Must
 * match the `lg:` classes the shell uses to switch drawer → static column.
 */
export const WIDE_LAYOUT_QUERY = "(min-width: 64rem)";

/** What {@link useSidebarCollapsed} returns. */
export interface SidebarCollapsedState {
  /** Whether the sidebar renders as the icon rail right now (always false below `lg`). */
  collapsed: boolean;
  /** Whether collapsing applies at the current width (`lg` and up). */
  collapsible: boolean;
  /** Flip the stored choice and persist it. */
  toggle: () => void;
}

/** Read the stored choice; anything but the JSON value `true` is "expanded". */
function loadCollapsed(): boolean {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_NAME) ?? "false") === true;
  } catch {
    /* corrupt value: fall back to expanded */
    return false;
  }
}

/** Persist the choice; storage failures are ignored (state still updates). */
function saveCollapsed(value: boolean) {
  try {
    localStorage.setItem(STORAGE_NAME, JSON.stringify(value));
  } catch {
    /* storage full or disabled: the choice just won't survive a reload */
  }
}

/** Subscribe to changes of the wide-layout media query. */
function subscribe(onChange: () => void): () => void {
  if (typeof window.matchMedia !== "function") return () => undefined;
  const query = window.matchMedia(WIDE_LAYOUT_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

/** Current answer of the wide-layout media query (false without matchMedia). */
function isWide(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(WIDE_LAYOUT_QUERY).matches;
}

/**
 * Track whether the left sidebar shows as the collapsed icon rail.
 *
 * Returns:
 *   The effective collapsed state, whether collapsing applies at this width,
 *   and a toggle that persists the choice.
 */
export function useSidebarCollapsed(): SidebarCollapsedState {
  const [stored, setStored] = useState(loadCollapsed);
  const collapsible = useSyncExternalStore(subscribe, isWide);

  function toggle() {
    const next = !stored;
    setStored(next);
    saveCollapsed(next);
  }

  return { collapsed: stored && collapsible, collapsible, toggle };
}
