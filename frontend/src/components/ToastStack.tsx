/**
 * Fixed-position stack of transient notifications.
 *
 * Purely presentational — `useToasts` owns the list and auto-dismiss
 * timers; this just renders them and forwards click-to-dismiss.
 *
 * Toasts float above the app, so they take the overlay shadow on the raised
 * surface; the kind (info / success / error) shows as a 3 px left edge and
 * icon colour from the accent / success / danger tokens, never a full fill.
 */
import { CheckCircle2, Info, X, XCircle } from "lucide-react";
import type { Toast } from "../hooks/useToasts";
import { cx, iconButtonClass } from "./ui/styles";

/** Props for {@link ToastStack}. */
export interface ToastStackProps {
  toasts: Toast[];
  onDismiss: (id: string) => void;
}

/** Left-edge colour per kind (an inset shadow, so the border stays 1 px). */
const TONE_EDGE: Record<Toast["tone"], string> = {
  info: "shadow-[inset_3px_0_0_var(--color-accent),var(--shadow-overlay)]",
  success: "shadow-[inset_3px_0_0_var(--color-success),var(--shadow-overlay)]",
  error: "shadow-[inset_3px_0_0_var(--color-danger),var(--shadow-overlay)]",
};

/** Icon colour per kind. */
const TONE_ICON_COLOUR: Record<Toast["tone"], string> = {
  info: "text-accent-text",
  success: "text-success",
  error: "text-danger",
};

const TONE_ICONS: Record<Toast["tone"], typeof Info> = {
  info: Info,
  success: CheckCircle2,
  error: XCircle,
};

/** Bottom-right stack of dismissable, auto-expiring toasts. */
export function ToastStack({ toasts, onDismiss }: ToastStackProps) {
  if (toasts.length === 0) return null;

  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-50 flex w-80 flex-col gap-2">
      {toasts.map((toast) => {
        const Icon = TONE_ICONS[toast.tone];
        return (
          <div
            key={toast.id}
            role="status"
            className={cx(
              "pointer-events-auto flex animate-panel-in items-start gap-2 rounded-lg border border-border",
              "bg-surface-raised py-2 pr-2 pl-3.5 text-sm text-text",
              TONE_EDGE[toast.tone],
            )}
          >
            <Icon size={16} className={cx("mt-0.5 shrink-0", TONE_ICON_COLOUR[toast.tone])} aria-hidden="true" />
            <p className="min-w-0 flex-1">{toast.message}</p>
            <button
              type="button"
              onClick={() => onDismiss(toast.id)}
              aria-label="Dismiss notification"
              className={cx(iconButtonClass("sm"), "-my-1")}
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
