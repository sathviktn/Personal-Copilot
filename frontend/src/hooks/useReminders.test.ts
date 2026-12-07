/**
 * Tests for the reminders hook behind the Upcoming panel (#80).
 *
 * Two layers:
 *   - `groupReminders` / `describeActionError` are pure, so the grouping
 *     rules (which state lands in which group, sort order, the 30-day
 *     horizon, and — #146 — that no reminder the user still has to deal with
 *     is ever left out of every group) and the error-message shaping are
 *     tested without React.
 *   - `useReminders` is tested with `remindersApi` spied: initial load,
 *     keeping the last good list when a later poll fails (the panel must
 *     still cite its sources offline), the 60-second poll, and `act`
 *     applying the server's row or toasting a 409/422.
 */
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, remindersApi } from "../api/client";
import type { Reminder, ReminderState } from "../api/client";
import {
  describeActionError,
  groupReminders,
  useReminders,
} from "./useReminders";

/** Build a reminder fixture; each test overrides only what it inspects. */
function reminder(overrides: Partial<Reminder> = {}): Reminder {
  return {
    id: "r1",
    fact_id: "f1",
    title: "Southbank Energy: AUD 184.20 due 18 Dec 2026",
    state: "scheduled",
    due_date: "2026-12-18",
    remind_at: "2026-12-16T22:00:00Z",
    snooze_until: null,
    overdue: false,
    is_autopay: false,
    payee: "Southbank Energy",
    amount: "184.20",
    currency: "AUD",
    confidence: "high",
    evidence: "Your bill of $184.20 is due on 18 December 2026.",
    sender: "billing@southbank.example",
    subject: "Your December bill",
    received_at: "2026-12-01T03:15:00Z",
    gmail_message_id: "18c0ffee",
    gmail_thread_id: "18c0ffee",
    created_at: "2026-12-01T03:20:00Z",
    updated_at: "2026-12-01T03:20:00Z",
    ...overrides,
  };
}

/** Local noon on 3 Dec 2026 — the "today" every grouping test uses. */
const NOW = new Date(2026, 11, 3, 12, 0, 0);

describe("groupReminders", () => {
  it("routes each state to its group and hides done/dismissed", () => {
    const groups = groupReminders(
      [
        reminder({ id: "due", state: "due" }),
        reminder({ id: "scheduled", state: "scheduled" }),
        reminder({ id: "snoozed", state: "snoozed" }),
        reminder({ id: "review", state: "needs_review" }),
        reminder({ id: "done", state: "done" }),
        reminder({ id: "dismissed", state: "dismissed" }),
      ],
      NOW,
    );

    expect(groups.due.map((r) => r.id)).toEqual(["due"]);
    expect(groups.upcoming.map((r) => r.id)).toEqual(["scheduled", "snoozed"]);
    expect(groups.needsReview.map((r) => r.id)).toEqual(["review"]);
  });

  it("sorts Due with overdue first, then by due date", () => {
    const groups = groupReminders(
      [
        reminder({ id: "later", state: "due", due_date: "2026-12-05" }),
        reminder({ id: "tomorrow", state: "due", due_date: "2026-12-04" }),
        reminder({
          id: "overdue-new",
          state: "due",
          due_date: "2026-12-02",
          overdue: true,
        }),
        reminder({
          id: "overdue-old",
          state: "due",
          due_date: "2026-11-20",
          overdue: true,
        }),
      ],
      NOW,
    );

    expect(groups.due.map((r) => r.id)).toEqual([
      "overdue-old",
      "overdue-new",
      "tomorrow",
      "later",
    ]);
  });

  it("sorts Upcoming and Needs your check by due date", () => {
    const groups = groupReminders(
      [
        reminder({ id: "b", state: "scheduled", due_date: "2026-12-20" }),
        reminder({ id: "a", state: "snoozed", due_date: "2026-12-10" }),
        reminder({ id: "d", state: "needs_review", due_date: "2026-12-09" }),
        reminder({ id: "c", state: "needs_review", due_date: "2026-12-07" }),
      ],
      NOW,
    );

    expect(groups.upcoming.map((r) => r.id)).toEqual(["a", "b"]);
    expect(groups.needsReview.map((r) => r.id)).toEqual(["c", "d"]);
  });

  it("limits Upcoming to due dates within the next 30 days", () => {
    const groups = groupReminders(
      [
        // 3 Dec + 30 days = 2 Jan: the last day that still counts.
        reminder({ id: "edge", state: "scheduled", due_date: "2027-01-02" }),
        reminder({ id: "beyond", state: "scheduled", due_date: "2027-01-03" }),
        // A snoozed overdue bill has a past due date; it must stay visible.
        reminder({ id: "past", state: "snoozed", due_date: "2026-11-28" }),
      ],
      NOW,
    );

    expect(groups.upcoming.map((r) => r.id)).toEqual(["past", "edge"]);
  });

  it("does not apply the horizon to Due or Needs your check", () => {
    const groups = groupReminders(
      [
        reminder({ id: "due", state: "due", due_date: "2027-06-01" }),
        reminder({ id: "review", state: "needs_review", due_date: "2027-06-01" }),
      ],
      NOW,
    );

    expect(groups.due).toHaveLength(1);
    expect(groups.needsReview).toHaveLength(1);
  });

  // #146: a confirmed reminder beyond the horizon used to land in no group
  // and vanish from the panel (e.g. an annual renewal confirmed today).
  it("puts confirmed reminders due beyond the horizon in Later, by due date", () => {
    const groups = groupReminders(
      [
        // 3 Dec + 90 days = 3 Mar; listed first to prove the sort.
        reminder({ id: "snoozed-90", state: "snoozed", due_date: "2027-03-03" }),
        // 3 Dec + 45 days = 17 Jan.
        reminder({ id: "scheduled-45", state: "scheduled", due_date: "2027-01-17" }),
      ],
      NOW,
    );

    expect(groups.later.map((r) => r.id)).toEqual(["scheduled-45", "snoozed-90"]);
    expect(groups.upcoming).toEqual([]);
  });

  it("splits Upcoming and Later exactly at the 30-day horizon", () => {
    const rows = [
      reminder({ id: "day-30", state: "scheduled", due_date: "2027-01-02" }),
      reminder({ id: "day-31", state: "scheduled", due_date: "2027-01-03" }),
    ];

    const groups = groupReminders(rows, NOW);
    expect(groups.upcoming.map((r) => r.id)).toEqual(["day-30"]);
    expect(groups.later.map((r) => r.id)).toEqual(["day-31"]);

    // The horizon follows the clock: one day later, day 31 is in range.
    const nextDay = groupReminders(rows, new Date(2026, 11, 4, 12, 0, 0));
    expect(nextDay.upcoming.map((r) => r.id)).toEqual(["day-30", "day-31"]);
    expect(nextDay.later).toEqual([]);
  });

  it("keeps Later empty for Due and Needs your check, whatever the due date", () => {
    const groups = groupReminders(
      [
        reminder({ id: "due", state: "due", due_date: "2027-06-01" }),
        reminder({ id: "review", state: "needs_review", due_date: "2027-06-01" }),
      ],
      NOW,
    );

    expect(groups.later).toEqual([]);
  });

  describe("never drops a reminder the user still has to deal with (#146)", () => {
    /** States the panel must always show; `done`/`dismissed` are hidden. */
    const VISIBLE_STATES: ReminderState[] = [
      "scheduled",
      "snoozed",
      "due",
      "needs_review",
    ];
    /** Due dates around every boundary the grouping rules look at. */
    const DUE_DATES = [
      "2025-12-03", // a year overdue
      "2026-12-02", // yesterday
      "2026-12-03", // today
      "2027-01-02", // horizon day (today + 30)
      "2027-01-03", // first day beyond the horizon
      "2027-01-17", // today + 45
      "2027-12-03", // a year out
    ];
    const CASES = VISIBLE_STATES.flatMap((state) =>
      DUE_DATES.map((due_date) => ({ state, due_date })),
    );

    it.each(CASES)(
      "$state due $due_date lands in exactly one group",
      ({ state, due_date }) => {
        const groups = groupReminders(
          [reminder({ id: "only", state, due_date })],
          NOW,
        );

        // Every group, including any added later: the total across all of
        // them must be exactly this one row.
        const placed = Object.values(groups).flat();
        expect(placed.map((r) => r.id)).toEqual(["only"]);
      },
    );

    it("places every row of the whole table once when grouped together", () => {
      const rows = CASES.map((c, index) =>
        reminder({ id: `row-${index}`, ...c }),
      );

      const placed = Object.values(groupReminders(rows, NOW)).flat();

      expect(placed.map((r) => r.id).sort()).toEqual(
        rows.map((r) => r.id).sort(),
      );
    });

    it.each(["done", "dismissed"] as const)(
      "still hides %s rows from every group",
      (state) => {
        const groups = groupReminders(
          DUE_DATES.map((due_date, index) =>
            reminder({ id: `row-${index}`, state, due_date }),
          ),
          NOW,
        );

        expect(Object.values(groups).flat()).toEqual([]);
      },
    );
  });
});

describe("describeActionError", () => {
  it("drops the status prefix from a 409 so the toast reads as a sentence", () => {
    const err = new ApiError(
      "409 Cannot confirm a reminder that is 'done'",
      409,
      { detail: "Cannot confirm a reminder that is 'done'" },
    );
    expect(describeActionError(err)).toBe(
      "Cannot confirm a reminder that is 'done'",
    );
  });

  it("joins FastAPI validation messages for a 422", () => {
    // 422 `detail` is a list of objects; `String()` on it would print
    // "[object Object]", which is what the raw ApiError message contains.
    const err = new ApiError("422 [object Object]", 422, {
      detail: [
        { loc: ["body", "edit", "amount"], msg: "Input should be a valid decimal" },
        { loc: ["body", "edit", "currency"], msg: "String should have 3 characters" },
      ],
    });
    expect(describeActionError(err)).toBe(
      "Input should be a valid decimal; String should have 3 characters",
    );
  });

  it("falls back to the error message, then to a generic sentence", () => {
    expect(describeActionError(new ApiError("500 boom", 500, null))).toBe(
      "500 boom",
    );
    expect(describeActionError(new Error("offline"))).toBe(
      "Could not update the reminder",
    );
  });
});

describe("useReminders", () => {
  const pushToast = vi.fn();

  beforeEach(() => {
    pushToast.mockClear();
  });

  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("makes no request while Gmail is off (#256)", async () => {
    vi.useFakeTimers();
    const list = vi.spyOn(remindersApi, "listReminders").mockResolvedValue({ reminders: [] });

    const { result } = renderHook(() => useReminders(pushToast, false));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5 * 60_000);
    });

    expect(list).not.toHaveBeenCalled();
    expect(result.current.loading).toBe(false);
    expect(result.current.reminders).toEqual([]);
  });

  it("loads reminders on mount and exposes them grouped", async () => {
    const list = vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [
        reminder({ id: "due", state: "due" }),
        reminder({ id: "review", state: "needs_review" }),
      ],
    });

    const { result } = renderHook(() => useReminders(pushToast));

    // First render: nothing loaded yet.
    expect(result.current.loading).toBe(true);
    expect(result.current.reminders).toEqual([]);

    await waitFor(() => expect(result.current.loading).toBe(false));
    // No state filter: the backend default (everything but dismissed).
    expect(list).toHaveBeenCalledWith();
    expect(result.current.reminders).toHaveLength(2);
    expect(result.current.groups.due.map((r) => r.id)).toEqual(["due"]);
    expect(result.current.groups.needsReview.map((r) => r.id)).toEqual([
      "review",
    ]);
    expect(result.current.error).toBeNull();
  });

  it("reports a load failure", async () => {
    vi.spyOn(remindersApi, "listReminders").mockRejectedValue(
      new Error("offline"),
    );

    const { result } = renderHook(() => useReminders(pushToast));

    await waitFor(() =>
      expect(result.current.error).toBe("Could not load reminders"),
    );
    expect(result.current.loading).toBe(false);
    expect(result.current.reminders).toEqual([]);
  });

  it("polls every 60 seconds and stops after unmount", async () => {
    vi.useFakeTimers();
    const list = vi
      .spyOn(remindersApi, "listReminders")
      .mockResolvedValue({ reminders: [] });

    const { unmount } = renderHook(() => useReminders(pushToast));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0); // first poll is deferred (#256)
    });
    expect(list).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(list).toHaveBeenCalledTimes(2);

    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(180_000);
    });
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("keeps the last good list when a later poll fails (offline)", async () => {
    vi.useFakeTimers();
    vi.spyOn(remindersApi, "listReminders")
      .mockResolvedValueOnce({ reminders: [reminder()] })
      .mockRejectedValue(new Error("offline"));

    const { result } = renderHook(() => useReminders(pushToast));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.reminders).toHaveLength(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    // The error is surfaced, but evidence/sender/subject stay on screen.
    expect(result.current.error).toBe("Could not load reminders");
    expect(result.current.reminders).toHaveLength(1);
    expect(result.current.groups.upcoming).toHaveLength(1);
  });

  it("clears the error once a poll succeeds again", async () => {
    vi.useFakeTimers();
    vi.spyOn(remindersApi, "listReminders")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ reminders: [reminder()] });

    const { result } = renderHook(() => useReminders(pushToast));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.error).toBe("Could not load reminders");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(result.current.error).toBeNull();
    expect(result.current.reminders).toHaveLength(1);
  });

  it("refresh() re-fetches on demand", async () => {
    const list = vi
      .spyOn(remindersApi, "listReminders")
      .mockResolvedValue({ reminders: [] });

    const { result } = renderHook(() => useReminders(pushToast));
    await waitFor(() => expect(result.current.loading).toBe(false));

    list.mockResolvedValue({ reminders: [reminder()] });
    await act(async () => {
      await result.current.refresh();
    });

    expect(result.current.reminders).toHaveLength(1);
  });

  it("act() sends the request and applies the row the server returns", async () => {
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder({ id: "r1", state: "due" })],
    });
    const update = vi
      .spyOn(remindersApi, "updateReminder")
      .mockResolvedValue(reminder({ id: "r1", state: "done" }));

    const { result } = renderHook(() => useReminders(pushToast));
    await waitFor(() => expect(result.current.groups.due).toHaveLength(1));

    let ok = false;
    await act(async () => {
      ok = await result.current.act("r1", { action: "done" });
    });

    expect(ok).toBe(true);
    expect(update).toHaveBeenCalledWith("r1", { action: "done" });
    // `done` is not shown in any group, so the item leaves the panel
    // without waiting for the next poll.
    expect(result.current.groups.due).toHaveLength(0);
    expect(pushToast).not.toHaveBeenCalled();
  });

  it("act() moves a confirmed review item into its new group", async () => {
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder({ id: "r1", state: "needs_review" })],
    });
    vi.spyOn(remindersApi, "updateReminder").mockResolvedValue(
      reminder({ id: "r1", state: "scheduled" }),
    );

    const { result } = renderHook(() => useReminders(pushToast));
    await waitFor(() =>
      expect(result.current.groups.needsReview).toHaveLength(1),
    );

    await act(async () => {
      await result.current.act("r1", { action: "confirm" });
    });

    expect(result.current.groups.needsReview).toHaveLength(0);
    expect(result.current.groups.upcoming.map((r) => r.id)).toEqual(["r1"]);
  });

  it("act() toasts a 409 and re-fetches the stale list", async () => {
    const list = vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder({ id: "r1", state: "needs_review" })],
    });
    vi.spyOn(remindersApi, "updateReminder").mockRejectedValue(
      new ApiError("409 Cannot snooze a reminder that is 'needs_review'", 409, {
        detail: "Cannot snooze a reminder that is 'needs_review'",
      }),
    );

    const { result } = renderHook(() => useReminders(pushToast));
    await waitFor(() => expect(result.current.loading).toBe(false));

    let ok = true;
    await act(async () => {
      ok = await result.current.act("r1", {
        action: "snooze",
        snooze_until: "2026-12-04T01:00:00.000Z",
      });
    });

    expect(ok).toBe(false);
    expect(pushToast).toHaveBeenCalledWith(
      "Cannot snooze a reminder that is 'needs_review'",
      "error",
    );
    // A rejected transition means our copy was out of date: load again.
    expect(list).toHaveBeenCalledTimes(2);
    expect(result.current.reminders).toHaveLength(1);
  });

  it("act() toasts a readable 422 validation message", async () => {
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder()],
    });
    vi.spyOn(remindersApi, "updateReminder").mockRejectedValue(
      new ApiError("422 [object Object]", 422, {
        detail: [{ loc: ["body"], msg: "Input should be a valid decimal" }],
      }),
    );

    const { result } = renderHook(() => useReminders(pushToast));
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await result.current.act("r1", { action: "edit", amount: "abc" });
    });

    expect(pushToast).toHaveBeenCalledWith(
      "Input should be a valid decimal",
      "error",
    );
  });

  it("ignores a load that resolves after unmount", async () => {
    let resolve: (value: { reminders: Reminder[] }) => void = () => {};
    vi.spyOn(remindersApi, "listReminders").mockReturnValue(
      new Promise((r) => {
        resolve = r;
      }),
    );
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});

    const { result, unmount } = renderHook(() => useReminders(pushToast));
    unmount();
    await act(async () => resolve({ reminders: [reminder()] }));

    expect(result.current.reminders).toEqual([]);
    expect(errors).not.toHaveBeenCalled();
  });
});
