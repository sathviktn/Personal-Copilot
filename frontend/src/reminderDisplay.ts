/**
 * Pure display and request helpers for the Upcoming panel (#80).
 *
 * Lives outside `components/UpcomingPanel.tsx` for two reasons: component
 * files in this project export components only (the react-refresh lint rule
 * keeps hot reload working that way), and pure functions are the cheapest
 * thing to unit-test — the date and "only changed fields" rules below are
 * exactly where off-by-one and stale-value bugs hide.
 *
 * Nothing here touches React, the network, or the clock except
 * `snoozeUntil`, whose "now" is injectable.
 */
import type { Reminder, ReminderUpdateRequest } from "./api/client";

/** One day in milliseconds — the fixed "Snooze 1 day" length. */
const DAY_MS = 24 * 60 * 60 * 1000;

/** The `edit` variant of the PATCH body. */
export type ReminderEditRequest = Extract<
  ReminderUpdateRequest,
  { action: "edit" }
>;

/** Raw text of the inline edit form's four inputs. */
export interface EditDraft {
  payee: string;
  amount: string;
  currency: string;
  /** `YYYY-MM-DD`, as an `<input type="date">` reports it. */
  dueDate: string;
}

/**
 * Deep link to one message in Gmail's web UI.
 *
 * This URL shape is a convenience, not a documented Google API (design §7):
 * the evidence quote and sender/subject/date stored locally are the real
 * citation, so the panel stays truthful if Google changes the format.
 */
export function gmailMessageUrl(messageId: string): string {
  return `https://mail.google.com/mail/u/0/#all/${encodeURIComponent(messageId)}`;
}

/**
 * Format a `YYYY-MM-DD` due date in the browser's locale.
 *
 * Builds the `Date` from year/month/day parts on purpose:
 * `new Date("2026-12-01")` means UTC midnight, which renders as 30 Nov in
 * any timezone west of Greenwich. A due date is a calendar day, not an
 * instant, so it must not shift with the viewer's offset.
 *
 * Returns:
 *   e.g. "18 Dec 2026" (en-AU) or "Dec 18, 2026" (en-US); the input
 *   unchanged if it is not an ISO date.
 */
export function formatDueDate(isoDate: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate);
  if (!match) return isoDate;
  const [, year, month, day] = match;
  return new Date(
    Number(year),
    Number(month) - 1,
    Number(day),
  ).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/**
 * "AUD 184.20", or a fallback when the extractor found no amount.
 *
 * The amount stays the backend's decimal *string* end to end — parsing it
 * into a float just to print it could change the digits.
 */
export function formatAmount(reminder: Reminder): string {
  if (!reminder.amount) return "Amount unknown";
  return reminder.currency
    ? `${reminder.currency} ${reminder.amount}`
    : reminder.amount;
}

/** Short name for a reminder in button labels: the payee, else the subject. */
export function reminderName(reminder: Reminder): string {
  return reminder.payee ?? reminder.subject;
}

/**
 * `snooze_until` for "Snooze 1 day": 24 hours from now as an ISO instant.
 *
 * `toISOString()` always ends in `Z`, which is the UTC offset the backend
 * insists on (a naive timestamp is a 422).
 */
export function snoozeUntil(nowMs: number = Date.now()): string {
  return new Date(nowMs + DAY_MS).toISOString();
}

/** The edit form's starting values for a reminder. */
export function draftFromReminder(reminder: Reminder): EditDraft {
  return {
    payee: reminder.payee ?? "",
    amount: reminder.amount ?? "",
    currency: reminder.currency ?? "",
    dueDate: reminder.due_date,
  };
}

/**
 * Build the `edit` PATCH body from the form, with only the changed fields.
 *
 * Values are trimmed and the currency upper-cased before comparing, so
 * retyping "aud" over "AUD" is not a change. A blanked field counts as
 * unchanged because the API has no way to unset a value.
 *
 * Returns:
 *   The request, or `null` when nothing changed — the caller must not send
 *   an empty edit (the API answers 422).
 */
export function buildEditRequest(
  reminder: Reminder,
  draft: EditDraft,
): ReminderEditRequest | null {
  const request: ReminderEditRequest = { action: "edit" };
  const payee = draft.payee.trim();
  if (payee && payee !== reminder.payee) request.payee = payee;
  const amount = draft.amount.trim();
  if (amount && amount !== reminder.amount) request.amount = amount;
  const currency = draft.currency.trim().toUpperCase();
  if (currency && currency !== reminder.currency) request.currency = currency;
  if (draft.dueDate && draft.dueDate !== reminder.due_date) {
    request.due_date = draft.dueDate;
  }
  // Only `action` present means no field made it through.
  return Object.keys(request).length > 1 ? request : null;
}
