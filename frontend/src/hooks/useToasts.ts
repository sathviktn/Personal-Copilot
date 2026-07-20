/**
 * Minimal transient-notification stack.
 *
 * Deliberately generic (not source-specific) so any future feature can
 * push a toast through the same stack `App.tsx` renders once. Each toast
 * auto-dismisses after a few seconds; `dismiss` lets a click close one early.
 */
import { useCallback, useRef, useState } from "react";

/** One transient notification. */
export interface Toast {
  id: string;
  message: string;
  tone: "info" | "success" | "error";
}

const AUTO_DISMISS_MS = 5000;

/** Narrow interface returned by `useToasts`. */
export interface UseToastsResult {
  toasts: Toast[];
  /** Show a new toast; it auto-dismisses after a few seconds. */
  pushToast: (message: string, tone?: Toast["tone"]) => void;
  /** Dismiss one toast immediately (e.g. on click). */
  dismiss: (id: string) => void;
}

/** Own the transient toast stack shown across the whole app. */
export function useToasts(): UseToastsResult {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());

  const dismiss = useCallback((id: string) => {
    setToasts((prev) => prev.filter((toast) => toast.id !== id));
    const timer = timers.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
  }, []);

  const pushToast = useCallback(
    (message: string, tone: Toast["tone"] = "info") => {
      const id = crypto.randomUUID();
      setToasts((prev) => [...prev, { id, message, tone }]);
      timers.current.set(
        id,
        setTimeout(() => dismiss(id), AUTO_DISMISS_MS),
      );
    },
    [dismiss],
  );

  return { toasts, pushToast, dismiss };
}
