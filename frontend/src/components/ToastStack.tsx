/**
 * Fixed-position stack of transient notifications.
 *
 * Purely presentational — `useToasts` owns the list and auto-dismiss
 * timers; this just renders them and forwards click-to-dismiss.
 */
import { CheckCircle2, Info, X, XCircle } from "lucide-react";
import type { Toast } from "../hooks/useToasts";

/** Props for {@link ToastStack}. */
export interface ToastStackProps {
  toasts: Toast[];
  onDismiss: (id: string) => void;
}

const TONE_STYLES: Record<Toast["tone"], string> = {
  info: "border-neutral-700 bg-neutral-900 text-neutral-100",
  success: "border-emerald-700 bg-emerald-950 text-emerald-100",
  error: "border-red-700 bg-red-950 text-red-100",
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
            className={`pointer-events-auto flex items-start gap-2 rounded-lg border px-3 py-2 text-sm shadow-lg ${TONE_STYLES[toast.tone]}`}
          >
            <Icon size={16} className="mt-0.5 shrink-0" />
            <p className="min-w-0 flex-1">{toast.message}</p>
            <button
              type="button"
              onClick={() => onDismiss(toast.id)}
              aria-label="Dismiss notification"
              className="shrink-0 rounded p-0.5 opacity-70 hover:opacity-100"
            >
              <X size={14} />
            </button>
          </div>
        );
      })}
    </div>
  );
}
