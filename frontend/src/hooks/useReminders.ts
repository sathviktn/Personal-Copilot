/**
 * Reminders hook behind the Upcoming panel (#80, design §7 of
 * `docs/proactive-assistant.md`).
 *
 * Loads `GET /reminders` on mount and every 60 seconds (a polling hook like
 * `useHealth`, on the shared `startSequentialPolling` helper), groups the
 * rows for the panel, and applies user actions through
 * `PATCH /reminders/{id}`.
 *
 * Load-bearing decisions:
 *   - **Grouping is a pure exported function** (`groupReminders`), so the
 *     rules are unit-tested without React and the panel stays presentational.
 *   - **A failed poll keeps the last good list.** Only `error` changes, so
 *     every item still shows its evidence quote and sender/subject/date when
 *     the backend (or the network) is down — the reminder's citation is the
 *     locally loaded data, not the Gmail link.
 *   - **Actions are not optimistic.** The backend owns the state machine
 *     (`confirm` lands in `scheduled` *or* `due`; `edit` recomputes title and
 *     `overdue`), so `act` waits for the PATCH and swaps in the row the server
 *     returns — one round trip, no guessing, no rollback path. A rejected
 *     action (409 stale transition, 422 bad field) becomes an error toast and
 *     a re-fetch, because a 409 means our copy was out of date.
 *   - **Off means silent (#256).** While Gmail is off (`/health` features)
 *     the backend 404s every `/reminders` route, so the hook makes no
 *     request at all and reports an empty, settled list.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, remindersApi } from "../api/client";
import type { Reminder, ReminderUpdateRequest } from "../api/client";
import { startSequentialPolling } from "../polling";
import type { Toast } from "./useToasts";

/** How often to re-fetch `/reminders`. */
const REMINDERS_INTERVAL_MS = 60_000;

/** "Upcoming" means due within this many days from today (local date). */
export const UPCOMING_HORIZON_DAYS = 30;

/**
 * The four lists the Upcoming panel renders, already sorted.
 *
 * Invariant (#146): every reminder whose state is `due`, `scheduled`,
 * `snoozed` or `needs_review` is in exactly one of these lists.
 */
export interface ReminderGroups {
  /** State `due`: overdue first, then by due date. */
  due: Reminder[];
  /** State `scheduled` or `snoozed`, due within the horizon, by due date. */
  upcoming: Reminder[];
  /** State `scheduled` or `snoozed`, due beyond the horizon, by due date. */
  later: Reminder[];
  /** State `needs_review` (low-confidence extraction), by due date. */
  needsReview: Reminder[];
}

/** Narrow interface returned by `useReminders`. */
export interface UseRemindersResult {
  /** Every reminder from the last successful load (all states the API sent). */
  reminders: Reminder[];
  /** `reminders` split into the panel's four groups. */
  groups: ReminderGroups;
  /** True until the first load settles (success or failure). */
  loading: boolean;
  /** Load failure message, or `null`; the previous list is kept either way. */
  error: string | null;
  /** Re-fetch once; also what the poll calls. */
  refresh: () => Promise<void>;
  /**
   * Apply one action to a reminder.
   *
   * Returns:
   *   `true` when the backend accepted it (the row is already updated in
   *   `reminders`), `false` when it was rejected (an error toast was pushed).
   */
  act: (id: string, req: ReminderUpdateRequest) => Promise<boolean>;
}

/** Format a `Date` as `YYYY-MM-DD` using its *local* calendar fields. */
function toLocalIsoDate(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

/** Order two reminders by `due_date` (ISO dates sort correctly as strings). */
function byDueDate(a: Reminder, b: Reminder): number {
  return a.due_date.localeCompare(b.due_date);
}

/**
 * Split reminders into the panel's groups.
 *
 * `done` and `dismissed` rows are dropped; nothing else ever is. The Upcoming
 * horizon is an upper bound only: a snoozed bill whose due date has already
 * passed stays listed, otherwise snoozing an overdue bill would make it vanish
 * until the snooze ends. Confirmed rows beyond the horizon go to Later rather
 * than nowhere (#146: an annual renewal confirmed today must stay visible).
 *
 * Args:
 *   reminders: Rows from `GET /reminders`, in any order.
 *   now: "Today" for the 30-day horizon; injectable so tests are deterministic.
 *
 * Returns:
 *   The four sorted groups.
 */
export function groupReminders(
  reminders: Reminder[],
  now: Date = new Date(),
): ReminderGroups {
  // Date arithmetic on the day field rolls over months/years for us.
  const horizon = toLocalIsoDate(
    new Date(
      now.getFullYear(),
      now.getMonth(),
      now.getDate() + UPCOMING_HORIZON_DAYS,
    ),
  );
  const due = reminders
    .filter((r) => r.state === "due")
    // Booleans subtract as 0/1: overdue (true) sorts ahead of not overdue.
    .sort((a, b) => Number(b.overdue) - Number(a.overdue) || byDueDate(a, b));
  // Confirmed-but-not-yet-due rows, split once on the horizon below so the
  // two halves cannot overlap or leave a gap between them.
  const confirmed = reminders
    .filter((r) => r.state === "scheduled" || r.state === "snoozed")
    .sort(byDueDate);
  const upcoming = confirmed.filter((r) => r.due_date <= horizon);
  const later = confirmed.filter((r) => r.due_date > horizon);
  const needsReview = reminders
    .filter((r) => r.state === "needs_review")
    .sort(byDueDate);
  return { due, upcoming, later, needsReview };
}

/**
 * Turn a failed `updateReminder` into one readable sentence for a toast.
 *
 * `ApiError.message` is `"<status> <detail>"`, and for a FastAPI 422 the
 * detail is a list of objects that stringifies to `[object Object]`. This
 * reads the parsed body instead: a string detail (404/409) is used as is,
 * a validation list is joined from each entry's `msg`.
 */
export function describeActionError(err: unknown): string {
  if (!(err instanceof ApiError)) return "Could not update the reminder";
  const detail =
    err.body && typeof err.body === "object" && "detail" in err.body
      ? (err.body as { detail: unknown }).detail
      : null;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry: unknown) =>
        entry && typeof entry === "object" && "msg" in entry
          ? String((entry as { msg: unknown }).msg)
          : "",
      )
      .filter(Boolean);
    if (messages.length > 0) return messages.join("; ");
  }
  return err.message;
}

/**
 * Own the reminder list for the lifetime of the component: load, poll,
 * group, and apply actions.
 *
 * Args:
 *   pushToast: The shared toast stack's push function; used for rejected
 *     actions (409/422), never for background poll failures (those only set
 *     `error`, so a flaky network doesn't spam toasts every minute).
 *   enabled: Whether Gmail is on. False: no request, empty list.
 */
export function useReminders(
  pushToast: (message: string, tone?: Toast["tone"]) => void,
  enabled = true,
): UseRemindersResult {
  const [reminders, setReminders] = useState<Reminder[]>([]);
  // "Today" for the 30-day horizon, refreshed on every successful load so a
  // tab left open overnight regroups against the new date.
  const [asOf, setAsOf] = useState(() => Date.now());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Ref, not state: guards late promise resolutions after unmount without
  // causing a render (same job as `cancelled` in `useHealth`).
  const mounted = useRef(true);

  const refresh = useCallback(async () => {
    try {
      const { reminders: rows } = await remindersApi.listReminders();
      if (!mounted.current) return;
      setReminders(rows);
      setAsOf(Date.now());
      setError(null);
    } catch {
      // Deliberately leaves `reminders` alone: the last good list stays on
      // screen, so items keep citing their source while offline.
      if (mounted.current) setError("Could not load reminders");
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    // Off: nothing to load. The returned values are derived below (empty,
    // settled), so no state is set here.
    if (!enabled) return;
    // Shared helper: runs `refresh` now, then again 60 s after each call
    // settles, so a slow backend never has two list requests in flight.
    const stop = startSequentialPolling(refresh, REMINDERS_INTERVAL_MS);
    return () => {
      mounted.current = false;
      stop();
    };
  }, [refresh, enabled]);

  const act = useCallback(
    async (id: string, req: ReminderUpdateRequest) => {
      try {
        const updated = await remindersApi.updateReminder(id, req);
        if (mounted.current) {
          setReminders((prev) =>
            prev.map((row) => (row.id === id ? updated : row)),
          );
        }
        return true;
      } catch (err) {
        pushToast(describeActionError(err), "error");
        // The usual cause is a stale row (e.g. already done in another tab).
        await refresh();
        return false;
      }
    },
    [pushToast, refresh],
  );

  const groups = useMemo(
    () => groupReminders(reminders, new Date(asOf)),
    [reminders, asOf],
  );

  // Off reads as an empty, settled list, whatever an earlier "on" loaded.
  if (!enabled) {
    return { reminders: [], groups: groupReminders([], new Date(asOf)), loading: false, error: null, refresh, act };
  }
  return { reminders, groups, loading, error, refresh, act };
}
