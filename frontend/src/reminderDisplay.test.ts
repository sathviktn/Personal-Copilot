/**
 * Tests for the Upcoming panel's pure helpers (#80).
 *
 * These pin the rules that are easy to get subtly wrong: a due date must
 * stay the same calendar day in every timezone, the Gmail link must escape
 * its id, and an edit must carry only the fields the user actually changed.
 */
import { describe, expect, it } from "vitest";

import type { Reminder } from "./api/client";
import {
  buildEditRequest,
  draftFromReminder,
  formatAmount,
  formatDueDate,
  gmailMessageUrl,
  reminderName,
  snoozeUntil,
} from "./reminderDisplay";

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

describe("reminderDisplay", () => {
  it("builds the Gmail deep link and escapes the id", () => {
    expect(gmailMessageUrl("18c0ffee")).toBe(
      "https://mail.google.com/mail/u/0/#all/18c0ffee",
    );
    expect(gmailMessageUrl("a/b c")).toBe(
      "https://mail.google.com/mail/u/0/#all/a%2Fb%20c",
    );
  });

  it("formats a due date as the same calendar day in any timezone", () => {
    // `new Date("2026-12-01")` is UTC midnight, which is 30 Nov in the
    // Americas; the formatter must build a *local* date instead.
    const text = formatDueDate("2026-12-01");
    expect(text).toContain("2026");
    expect(text).toMatch(/\b0?1\b/);
    expect(text).not.toContain("30");
  });

  it("returns an unparseable due date unchanged", () => {
    expect(formatDueDate("soon")).toBe("soon");
  });

  it("builds an edit request from changed fields only", () => {
    const original = reminder();
    const same = {
      payee: "Southbank Energy",
      amount: "184.20",
      currency: "AUD",
      dueDate: "2026-12-18",
    };

    expect(buildEditRequest(original, same)).toBeNull();
    expect(buildEditRequest(original, { ...same, currency: "aud" })).toBeNull();
    expect(buildEditRequest(original, { ...same, amount: " 190.00 " })).toEqual({
      action: "edit",
      amount: "190.00",
    });
    // A blanked field is "no change": the API has no way to unset a value.
    expect(buildEditRequest(original, { ...same, payee: "   " })).toBeNull();
  });

  it("treats a first value for a missing field as a change", () => {
    const original = reminder({ payee: null, amount: null, currency: null });
    expect(
      buildEditRequest(original, {
        payee: "Northside Power",
        amount: "",
        currency: "",
        dueDate: "2026-12-18",
      }),
    ).toEqual({ action: "edit", payee: "Northside Power" });
  });

  it("formats the amount with its currency, without touching the digits", () => {
    expect(formatAmount(reminder())).toBe("AUD 184.20");
    expect(formatAmount(reminder({ currency: null }))).toBe("184.20");
    expect(formatAmount(reminder({ amount: null }))).toBe("Amount unknown");
  });

  it("names a reminder by payee, falling back to the subject", () => {
    expect(reminderName(reminder())).toBe("Southbank Energy");
    expect(reminderName(reminder({ payee: null }))).toBe("Your December bill");
  });

  it("snoozes 24 hours ahead as a UTC instant", () => {
    const now = Date.parse("2026-12-03T01:00:00.000Z");
    expect(snoozeUntil(now)).toBe("2026-12-04T01:00:00.000Z");
  });

  it("starts the edit draft from the reminder, blanking missing fields", () => {
    expect(draftFromReminder(reminder({ payee: null }))).toEqual({
      payee: "",
      amount: "184.20",
      currency: "AUD",
      dueDate: "2026-12-18",
    });
  });
});
