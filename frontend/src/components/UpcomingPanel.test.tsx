/**
 * Tests for the Upcoming panel (#80).
 *
 * `UpcomingPanel` is presentational — groups and the `onAct` callback arrive
 * via props — so most tests render it with fixture groups and assert on what
 * is visible (payee, amount, due date, autopay badge, overdue marker,
 * evidence + source, Gmail link) and on the exact `ReminderUpdateRequest`
 * each button raises, including the review flow (Confirm; Edit sends only
 * changed fields). The *Later* group (#146) is tested as a disclosure: a
 * collapsed button with a count that expands to the same rows and actions as
 * Upcoming, and renders nothing at all when empty.
 *
 * The last block wires the real `useReminders` hook to the panel with
 * `remindersApi` spied, proving the buttons reach the right HTTP helper and
 * that already-loaded evidence stays visible when the backend goes away.
 */
import "@testing-library/jest-dom/vitest";

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { remindersApi } from "../api/client";
import type { Reminder } from "../api/client";
import { useReminders } from "../hooks/useReminders";
import type { ReminderGroups } from "../hooks/useReminders";
import { formatDueDate } from "../reminderDisplay";
import { UpcomingPanel } from "./UpcomingPanel";
import type { UpcomingPanelProps } from "./UpcomingPanel";

/** Build a reminder fixture; each test overrides only what it inspects. */
function reminder(overrides: Partial<Reminder> = {}): Reminder {
  return {
    id: "r1",
    fact_id: "f1",
    title: "Southbank Energy: AUD 184.20 due 18 Dec 2026",
    state: "due",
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

/** Groups with everything empty unless overridden. */
function groups(overrides: Partial<ReminderGroups> = {}): ReminderGroups {
  return { due: [], upcoming: [], later: [], needsReview: [], ...overrides };
}

/** Render with no-op defaults; each test overrides only what it inspects. */
function renderPanel(overrides: Partial<UpcomingPanelProps> = {}) {
  const props: UpcomingPanelProps = {
    groups: groups(),
    loading: false,
    error: null,
    theme: "light",
    onAct: vi.fn().mockResolvedValue(true),
    onClose: vi.fn(),
    ...overrides,
  };
  render(<UpcomingPanel {...props} />);
  return props;
}

const EMPTY_TEXT =
  "No upcoming bills. Connect Gmail in Settings to get reminders.";

describe("UpcomingPanel states", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows a loading message while the first load is in flight", () => {
    renderPanel({ loading: true });
    expect(screen.getByText("Loading reminders…")).toBeVisible();
    expect(screen.queryByText(EMPTY_TEXT)).not.toBeInTheDocument();
  });

  it("shows the empty state once loading finishes with nothing to show", () => {
    renderPanel();
    expect(screen.getByText(EMPTY_TEXT)).toBeVisible();
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("surfaces a load error as an alert instead of the empty state", () => {
    renderPanel({ error: "Could not load reminders" });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Could not load reminders",
    );
    // "No upcoming bills" would be a false claim when the load failed.
    expect(screen.queryByText(EMPTY_TEXT)).not.toBeInTheDocument();
  });

  it("keeps already-loaded items visible next to an error", () => {
    renderPanel({
      error: "Could not load reminders",
      groups: groups({ due: [reminder()] }),
    });
    expect(screen.getByRole("alert")).toBeVisible();
    expect(screen.getByText("Southbank Energy")).toBeVisible();
  });

  it("raises onClose from the close button", async () => {
    const props = renderPanel();
    await userEvent.click(screen.getByRole("button", { name: "Close upcoming" }));
    expect(props.onClose).toHaveBeenCalledTimes(1);
  });
});

describe("UpcomingPanel groups and items", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders the three groups with counts and list semantics", () => {
    renderPanel({
      groups: groups({
        due: [reminder({ id: "d1", payee: "Due Co" })],
        upcoming: [
          reminder({ id: "u1", state: "scheduled", payee: "Soon Co" }),
          reminder({ id: "u2", state: "snoozed", payee: "Later Co" }),
        ],
        needsReview: [
          reminder({ id: "n1", state: "needs_review", payee: "Maybe Co" }),
        ],
      }),
    });

    expect(screen.getByRole("heading", { name: "Due (1)" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Upcoming (2)" })).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "Needs your check (1)" }),
    ).toBeVisible();

    const due = screen.getByRole("list", { name: "Due" });
    expect(within(due).getAllByRole("listitem")).toHaveLength(1);
    expect(within(due).getByText("Due Co")).toBeVisible();

    const upcoming = screen.getByRole("list", { name: "Upcoming" });
    expect(within(upcoming).getAllByRole("listitem")).toHaveLength(2);

    const review = screen.getByRole("list", { name: "Needs your check" });
    expect(within(review).getByText("Maybe Co")).toBeVisible();
  });

  it("shows a zero count and a hint for a group with no items", () => {
    renderPanel({ groups: groups({ due: [reminder()] }) });
    expect(screen.getByRole("heading", { name: "Upcoming (0)" })).toBeVisible();
    expect(screen.getByText("Nothing in the next 30 days.")).toBeVisible();
    expect(screen.getByText("Nothing to check.")).toBeVisible();
  });

  it("shows payee, amount with currency, and the due date", () => {
    renderPanel({ groups: groups({ due: [reminder()] }) });

    expect(screen.getByText("Southbank Energy")).toBeVisible();
    expect(screen.getByText("AUD 184.20")).toBeVisible();
    // Machine-readable date on <time>; the visible text is locale-formatted.
    const due = screen.getByText(formatDueDate("2026-12-18"));
    expect(due.tagName).toBe("TIME");
    expect(due).toHaveAttribute("datetime", "2026-12-18");
  });

  it("shows the evidence quote and the source sender, subject and date", () => {
    renderPanel({ groups: groups({ due: [reminder()] }) });

    const quote = screen.getByText(
      "Your bill of $184.20 is due on 18 December 2026.",
    );
    expect(quote.closest("blockquote")).not.toBeNull();
    expect(screen.getByText("billing@southbank.example")).toBeVisible();
    expect(screen.getByText("Your December bill")).toBeVisible();
    const received = screen.getByText(
      new Date("2026-12-01T03:15:00Z").toLocaleDateString(),
    );
    expect(received).toHaveAttribute("datetime", "2026-12-01T03:15:00Z");
  });

  it("shows the autopay badge only on autopay reminders", () => {
    renderPanel({
      groups: groups({
        due: [
          reminder({ id: "a", payee: "Auto Co", is_autopay: true }),
          reminder({ id: "b", payee: "Manual Co", is_autopay: false }),
        ],
      }),
    });

    const items = screen.getAllByRole("listitem");
    expect(within(items[0]!).getByText("autopay")).toBeVisible();
    expect(within(items[1]!).queryByText("autopay")).not.toBeInTheDocument();
  });

  it("marks overdue reminders", () => {
    renderPanel({
      groups: groups({
        due: [
          reminder({ id: "a", overdue: true }),
          reminder({ id: "b", overdue: false }),
        ],
      }),
    });

    const items = screen.getAllByRole("listitem");
    expect(within(items[0]!).getByText("overdue")).toBeVisible();
    expect(within(items[1]!).queryByText("overdue")).not.toBeInTheDocument();
  });

  it("shows when a snoozed reminder comes back", () => {
    renderPanel({
      groups: groups({
        upcoming: [
          reminder({
            state: "snoozed",
            snooze_until: "2026-12-04T01:00:00Z",
          }),
        ],
      }),
    });
    expect(screen.getByText(/^snoozed until /)).toBeVisible();
  });

  it("falls back gracefully when payee or amount were not extracted", () => {
    renderPanel({
      groups: groups({
        needsReview: [
          reminder({
            state: "needs_review",
            payee: null,
            amount: null,
            currency: null,
          }),
        ],
      }),
    });

    expect(screen.getByText("Unknown payee")).toBeVisible();
    expect(screen.getByText("Amount unknown")).toBeVisible();
    // With no payee the buttons are named after the email subject.
    expect(
      screen.getByRole("button", { name: "Confirm Your December bill" }),
    ).toBeVisible();
  });

  it("links to the message in Gmail in a new tab without leaking the opener", () => {
    renderPanel({ groups: groups({ due: [reminder()] }) });

    const link = screen.getByRole("link", { name: /Open in Gmail/ });
    expect(link).toHaveAttribute(
      "href",
      "https://mail.google.com/mail/u/0/#all/18c0ffee",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });
});

describe("UpcomingPanel actions", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("raises done and dismiss for a due reminder", async () => {
    const props = renderPanel({ groups: groups({ due: [reminder()] }) });

    await userEvent.click(
      screen.getByRole("button", { name: "Mark Southbank Energy done" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Dismiss Southbank Energy" }),
    );

    expect(props.onAct).toHaveBeenNthCalledWith(1, "r1", { action: "done" });
    expect(props.onAct).toHaveBeenNthCalledWith(2, "r1", { action: "dismiss" });
  });

  it("snoozes for exactly 24 hours from now, as an ISO instant with offset", async () => {
    const now = Date.parse("2026-12-03T01:00:00.000Z");
    vi.spyOn(Date, "now").mockReturnValue(now);
    const props = renderPanel({
      groups: groups({ upcoming: [reminder({ state: "scheduled" })] }),
    });

    await userEvent.click(
      screen.getByRole("button", { name: "Snooze Southbank Energy 1 day" }),
    );

    // The trailing `Z` is the UTC offset the backend requires (naive → 422).
    expect(props.onAct).toHaveBeenCalledWith("r1", {
      action: "snooze",
      snooze_until: "2026-12-04T01:00:00.000Z",
    });
  });

  it("offers Done / Snooze / Dismiss but not Confirm / Edit once confirmed", () => {
    renderPanel({ groups: groups({ due: [reminder()] }) });

    expect(screen.getByRole("button", { name: /^Mark .* done$/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Snooze / })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Dismiss / })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Confirm / })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Edit / })).not.toBeInTheDocument();
  });

  it("disables an item's buttons while its action is in flight", async () => {
    let finish: (ok: boolean) => void = () => {};
    const onAct = vi.fn(
      () =>
        new Promise<boolean>((resolve) => {
          finish = resolve;
        }),
    );
    renderPanel({ groups: groups({ due: [reminder()] }), onAct });

    const done = screen.getByRole("button", { name: "Mark Southbank Energy done" });
    await userEvent.click(done);
    expect(done).toBeDisabled();
    expect(screen.getByRole("button", { name: "Dismiss Southbank Energy" })).toBeDisabled();

    finish(true);
    await waitFor(() => expect(done).toBeEnabled());
    // A double click must not have sent the action twice.
    expect(onAct).toHaveBeenCalledTimes(1);
  });
});

describe("UpcomingPanel review flow", () => {
  const review = () =>
    groups({ needsReview: [reminder({ state: "needs_review", confidence: "low" })] });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("offers Confirm / Edit / Dismiss but not Snooze (the API would 409)", () => {
    renderPanel({ groups: review() });

    expect(screen.getByRole("button", { name: "Confirm Southbank Energy" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Edit Southbank Energy" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Dismiss Southbank Energy" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Snooze / })).not.toBeInTheDocument();
  });

  it("confirms a review item", async () => {
    const props = renderPanel({ groups: review() });

    await userEvent.click(
      screen.getByRole("button", { name: "Confirm Southbank Energy" }),
    );

    expect(props.onAct).toHaveBeenCalledWith("r1", { action: "confirm" });
  });

  it("opens an edit form pre-filled with the extracted values", async () => {
    renderPanel({ groups: review() });

    await userEvent.click(screen.getByRole("button", { name: "Edit Southbank Energy" }));

    expect(screen.getByLabelText("Payee")).toHaveValue("Southbank Energy");
    expect(screen.getByLabelText("Amount")).toHaveValue("184.20");
    expect(screen.getByLabelText("Currency")).toHaveValue("AUD");
    expect(screen.getByLabelText("Due date")).toHaveValue("2026-12-18");
  });

  it("sends only the field that changed, then closes the form", async () => {
    const props = renderPanel({ groups: review() });
    await userEvent.click(screen.getByRole("button", { name: "Edit Southbank Energy" }));

    const amount = screen.getByLabelText("Amount");
    await userEvent.clear(amount);
    await userEvent.type(amount, "199.95");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(props.onAct).toHaveBeenCalledWith("r1", {
      action: "edit",
      amount: "199.95",
    });
    await waitFor(() =>
      expect(screen.queryByLabelText("Amount")).not.toBeInTheDocument(),
    );
  });

  it("sends every changed field, trimmed, with the currency upper-cased", async () => {
    const props = renderPanel({ groups: review() });
    await userEvent.click(screen.getByRole("button", { name: "Edit Southbank Energy" }));

    const payee = screen.getByLabelText("Payee");
    await userEvent.clear(payee);
    await userEvent.type(payee, "  Northside Power ");
    const currency = screen.getByLabelText("Currency");
    await userEvent.clear(currency);
    await userEvent.type(currency, "usd");
    // Date inputs don't take keystrokes reliably in jsdom; set the value.
    fireEvent.change(screen.getByLabelText("Due date"), {
      target: { value: "2026-12-20" },
    });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(props.onAct).toHaveBeenCalledWith("r1", {
      action: "edit",
      payee: "Northside Power",
      currency: "USD",
      due_date: "2026-12-20",
    });
  });

  it("closes without a request when nothing changed", async () => {
    const props = renderPanel({ groups: review() });
    await userEvent.click(screen.getByRole("button", { name: "Edit Southbank Energy" }));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    // The API rejects an empty edit (422), so don't send one.
    expect(props.onAct).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Payee")).not.toBeInTheDocument();
  });

  it("keeps the form open with the typed values when the save is rejected", async () => {
    const onAct = vi.fn().mockResolvedValue(false);
    renderPanel({ groups: review(), onAct });
    await userEvent.click(screen.getByRole("button", { name: "Edit Southbank Energy" }));

    const amount = screen.getByLabelText("Amount");
    await userEvent.clear(amount);
    await userEvent.type(amount, "abc");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(onAct).toHaveBeenCalledTimes(1));
    expect(screen.getByLabelText("Amount")).toHaveValue("abc");
  });

  it("cancels an edit without a request", async () => {
    const props = renderPanel({ groups: review() });
    await userEvent.click(screen.getByRole("button", { name: "Edit Southbank Energy" }));
    await userEvent.type(screen.getByLabelText("Payee"), " changed");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(props.onAct).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Payee")).not.toBeInTheDocument();
  });
});

describe("UpcomingPanel Later group (#146)", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  /** Two confirmed reminders beyond the 30-day horizon, already sorted. */
  function laterGroups(): ReminderGroups {
    return groups({
      later: [
        reminder({
          id: "l1",
          state: "scheduled",
          payee: "Harbour Insurance",
          due_date: "2027-01-17",
        }),
        reminder({
          id: "l2",
          state: "snoozed",
          payee: "Rego Renewal",
          due_date: "2027-03-03",
        }),
      ],
    });
  }

  it("renders nothing for Later when the group is empty", () => {
    renderPanel({ groups: groups({ due: [reminder()] }) });

    expect(screen.queryByRole("button", { name: /^Later/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Later/)).not.toBeInTheDocument();
  });

  it("starts collapsed, showing only a button with the count", () => {
    renderPanel({ groups: laterGroups() });

    const toggle = screen.getByRole("button", { name: "Later (2)" });
    expect(toggle).toBeVisible();
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("list", { name: "Later" })).not.toBeInTheDocument();
    expect(screen.queryByText("Harbour Insurance")).not.toBeInTheDocument();
  });

  it("expands to list its items in order, and collapses again", async () => {
    renderPanel({ groups: laterGroups() });
    const toggle = screen.getByRole("button", { name: "Later (2)" });

    await userEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const list = screen.getByRole("list", { name: "Later" });
    // aria-controls must point at the region the button shows and hides.
    expect(toggle).toHaveAttribute("aria-controls", list.id);
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]!).getByText("Harbour Insurance")).toBeVisible();
    expect(within(items[1]!).getByText("Rego Renewal")).toBeVisible();

    await userEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("list", { name: "Later" })).not.toBeInTheDocument();
  });

  it("gives Later items the same actions as Upcoming", async () => {
    const props = renderPanel({ groups: laterGroups() });
    await userEvent.click(screen.getByRole("button", { name: "Later (2)" }));

    await userEvent.click(
      screen.getByRole("button", { name: "Mark Harbour Insurance done" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Snooze Harbour Insurance 1 day" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Dismiss Harbour Insurance" }),
    );

    expect(props.onAct).toHaveBeenNthCalledWith(1, "l1", { action: "done" });
    expect(props.onAct).toHaveBeenNthCalledWith(2, "l1", {
      action: "snooze",
      snooze_until: expect.any(String),
    });
    expect(props.onAct).toHaveBeenNthCalledWith(3, "l1", { action: "dismiss" });
    // Confirmed rows, not review rows: no Confirm / Edit.
    expect(
      screen.queryByRole("button", { name: /^Confirm / }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Edit / })).not.toBeInTheDocument();
  });

  it("does not show the empty state when Later is the only group with items", () => {
    renderPanel({ groups: laterGroups() });

    expect(screen.queryByText(EMPTY_TEXT)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Later (2)" })).toBeVisible();
  });

  it("does not show the loading message over already-loaded Later items", () => {
    renderPanel({ loading: true, groups: laterGroups() });

    expect(screen.queryByText("Loading reminders…")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Later (2)" })).toBeVisible();
  });
});

describe("UpcomingPanel wired to useReminders", () => {
  /** The same wiring `App.tsx` does, minus the rest of the shell. */
  function Harness() {
    const reminders = useReminders(vi.fn());
    return (
      <UpcomingPanel
        groups={reminders.groups}
        loading={reminders.loading}
        error={reminders.error}
        theme="light"
        onAct={reminders.act}
        onClose={() => {}}
      />
    );
  }

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("sends the done request and removes the item", async () => {
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder()],
    });
    const update = vi
      .spyOn(remindersApi, "updateReminder")
      .mockResolvedValue(reminder({ state: "done" }));
    render(<Harness />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Mark Southbank Energy done" }),
    );

    expect(update).toHaveBeenCalledWith("r1", { action: "done" });
    await waitFor(() =>
      expect(screen.queryByText("Southbank Energy")).not.toBeInTheDocument(),
    );
  });

  it("sends an edit with only the changed field and shows the server's row", async () => {
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder({ state: "needs_review" })],
    });
    const update = vi
      .spyOn(remindersApi, "updateReminder")
      .mockResolvedValue(reminder({ state: "needs_review", amount: "199.95" }));
    render(<Harness />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Edit Southbank Energy" }),
    );
    const amount = screen.getByLabelText("Amount");
    await userEvent.clear(amount);
    await userEvent.type(amount, "199.95");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(update).toHaveBeenCalledWith("r1", { action: "edit", amount: "199.95" });
    expect(await screen.findByText("AUD 199.95")).toBeVisible();
  });

  it("keeps a confirmed reminder far in the future reachable and actionable (#146)", async () => {
    // 2099 is beyond the 30-day horizon whatever the real clock says, so this
    // row used to be in no group: the panel showed the empty state instead.
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder({ state: "scheduled", due_date: "2099-01-01" })],
    });
    const update = vi
      .spyOn(remindersApi, "updateReminder")
      .mockResolvedValue(reminder({ state: "done", due_date: "2099-01-01" }));
    render(<Harness />);

    await userEvent.click(await screen.findByRole("button", { name: "Later (1)" }));
    expect(screen.queryByText(EMPTY_TEXT)).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Mark Southbank Energy done" }),
    );

    expect(update).toHaveBeenCalledWith("r1", { action: "done" });
    // The last item is gone, so the Later section disappears with it.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /^Later/ })).not.toBeInTheDocument(),
    );
  });

  it("keeps evidence and source on screen when the backend is unreachable", async () => {
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [reminder()],
    });
    // The action fails at the network level, and so does the re-fetch after it.
    vi.spyOn(remindersApi, "updateReminder").mockRejectedValue(
      new TypeError("Failed to fetch"),
    );
    render(<Harness />);
    const done = await screen.findByRole("button", {
      name: "Mark Southbank Energy done",
    });
    vi.spyOn(remindersApi, "listReminders").mockRejectedValue(
      new TypeError("Failed to fetch"),
    );

    await userEvent.click(done);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not load reminders",
    );
    expect(
      screen.getByText("Your bill of $184.20 is due on 18 December 2026."),
    ).toBeVisible();
    expect(screen.getByText("billing@southbank.example")).toBeVisible();
    expect(screen.getByText("Your December bill")).toBeVisible();
  });
});
