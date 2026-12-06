/**
 * Shared class recipes for the small set of UI primitives (design pass,
 * "Index" direction).
 *
 * Load-bearing decisions:
 *   - **Class helpers, not wrappers, at the core.** Many existing elements
 *     already carry roles, refs and test hooks; a helper such as
 *     `buttonClass("secondary")` restyles them without changing the DOM, so
 *     accessible names, roles and the Playwright specs keep working. The
 *     thin components in `Button.tsx` / `Badge.tsx` use the same recipes.
 *   - **Tokens only.** Every colour is a semantic token from `index.css`
 *     (`bg-surface-raised`, `text-text-muted`, `bg-accent`, ...), so the
 *     recipes are theme-agnostic: no `dark` argument anywhere.
 *   - **Motion only on state change**: colour transitions on hover/press,
 *     a 1 px press nudge; all disabled by `prefers-reduced-motion`.
 */

/** Join class names, skipping falsy entries. */
export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

/** Visual weight of a button. */
export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
/** Height of a button. */
export type ButtonSize = "sm" | "md";

const BUTTON_BASE =
  "inline-flex items-center justify-center gap-1.5 rounded-md font-medium whitespace-nowrap " +
  "transition-colors duration-150 active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50 " +
  "disabled:active:translate-y-0";

const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  primary: "bg-accent text-accent-contrast hover:bg-accent-hover disabled:hover:bg-accent",
  secondary:
    "border border-border bg-surface-raised text-text hover:border-border-strong hover:bg-surface-hover " +
    "disabled:hover:bg-surface-raised",
  ghost: "text-text hover:bg-surface-hover disabled:hover:bg-transparent",
  danger: "border border-danger/40 bg-surface-raised text-danger hover:bg-danger-soft",
};

const BUTTON_SIZES: Record<ButtonSize, string> = {
  sm: "h-8 px-2.5 text-xs",
  md: "h-9 px-3.5 text-sm",
};

/** Classes for a text button. */
export function buttonClass(variant: ButtonVariant = "secondary", size: ButtonSize = "md"): string {
  return cx(BUTTON_BASE, BUTTON_VARIANTS[variant], BUTTON_SIZES[size]);
}

/** Classes for a square icon-only button (always give it an `aria-label`). */
export function iconButtonClass(size: ButtonSize = "md"): string {
  return cx(
    "inline-flex shrink-0 items-center justify-center rounded-md text-text-muted transition-colors duration-150",
    "hover:bg-surface-hover hover:text-text active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50",
    size === "sm" ? "h-7 w-7" : "h-9 w-9",
  );
}

/** Meaning of a status badge. */
export type BadgeTone = "neutral" | "accent" | "success" | "warning" | "danger";

const BADGE_TONES: Record<BadgeTone, string> = {
  neutral: "bg-surface-sunken text-text-muted",
  accent: "bg-accent-soft text-accent-text",
  success: "bg-success-soft text-success",
  warning: "bg-warning-soft text-warning",
  danger: "bg-danger-soft text-danger",
};

/** Classes for a small pill that states a status or a count. */
export function badgeClass(tone: BadgeTone = "neutral"): string {
  return cx("inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium", BADGE_TONES[tone]);
}

/** Classes for a bordered card on the raised surface. `interactive` adds hover. */
export function cardClass(interactive = false): string {
  return cx(
    "rounded-lg border border-border bg-surface-raised",
    interactive && "transition-colors duration-150 hover:border-border-strong hover:bg-surface-hover",
  );
}

/** Classes for a text input, textarea or select. */
export function inputClass(): string {
  return (
    "w-full rounded-md border border-border bg-surface-raised px-3 py-2 text-sm text-text " +
    "placeholder:text-text-muted transition-colors duration-150 hover:border-border-strong " +
    "focus:border-accent focus:outline-none focus-visible:outline-2 focus-visible:outline-offset-0 " +
    "focus-visible:outline-accent disabled:opacity-60"
  );
}

/** Classes for the full-screen layer behind a modal dialog. */
export function dialogBackdropClass(): string {
  return "fixed inset-0 z-50 flex items-center justify-center bg-surface-sunken/70 p-4 backdrop-blur-[2px]";
}

/** Classes for the modal dialog panel itself. */
export function dialogPanelClass(): string {
  return "w-full max-w-md animate-panel-in rounded-lg border border-border bg-surface-raised p-5 text-text shadow-overlay";
}

/** Classes for a skeleton placeholder line shown while content loads. */
export function skeletonClass(): string {
  return "animate-skeleton rounded-sm bg-surface-hover";
}

/**
 * Number of lit segments (0-5) for a similarity score in [0, 1].
 *
 * Rounds to the nearest fifth and clamps, so 0.92 lights 5 and 0.81 lights 4;
 * anything above zero lights at least one, so a weak citation still shows.
 */
export function relevanceSegments(score: number): number {
  if (!(score > 0)) return 0;
  return Math.min(5, Math.max(1, Math.round(score * 5)));
}
