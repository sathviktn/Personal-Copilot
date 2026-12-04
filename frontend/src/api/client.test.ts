/**
 * Tests for the Reminders (#79) helpers in the typed API client.
 *
 * `fetch` is stubbed so these check the wire contract only: the URL and
 * query string `listReminders` builds, the PATCH body `updateReminder`
 * sends, and that a 409 surfaces FastAPI's `detail` as an `ApiError`.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, knowledgeApi, remindersApi } from "./client";
import type { Reminder, ReminderListResponse } from "./client";

const reminder: Reminder = {
  id: "r-1",
  fact_id: "f-1",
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
  evidence: "Total amount due: $184.20",
  sender: "billing@example.com.au",
  subject: "Your bill",
  received_at: "2026-12-01T03:00:00Z",
  gmail_message_id: "m-1",
  gmail_thread_id: "t-1",
  created_at: "2026-12-01T03:00:05Z",
  updated_at: "2026-12-01T03:00:05Z",
};

function stubFetch(status: number, body: unknown) {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("remindersApi", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("lists reminders without a filter by default", async () => {
    const fetchMock = stubFetch(200, { reminders: [reminder] });

    const res: ReminderListResponse = await remindersApi.listReminders();

    expect(fetchMock.mock.calls[0][0]).toBe("/reminders");
    expect(res.reminders[0].amount).toBe("184.20");
  });

  it("repeats the state param for each requested state", async () => {
    const fetchMock = stubFetch(200, { reminders: [] });

    await remindersApi.listReminders(["due", "needs_review"]);

    expect(fetchMock.mock.calls[0][0]).toBe(
      "/reminders?state=due&state=needs_review",
    );
  });

  it("PATCHes a discriminated action body", async () => {
    const fetchMock = stubFetch(200, { ...reminder, state: "snoozed" });

    const res = await remindersApi.updateReminder("r-1", {
      action: "snooze",
      snooze_until: "2026-12-05T22:00:00Z",
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/reminders/r-1");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body)).toEqual({
      action: "snooze",
      snooze_until: "2026-12-05T22:00:00Z",
    });
    expect(res.state).toBe("snoozed");
  });

  it("surfaces a 409 transition error as ApiError with the detail", async () => {
    stubFetch(409, {
      detail: "Cannot confirm a reminder that is 'done'",
    });

    const err = await remindersApi
      .updateReminder("r-1", { action: "confirm" })
      .catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(409);
    expect((err as ApiError).message).toContain("Cannot confirm");
  });
});

describe("api.ingestDefaults", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reads the server chunk defaults from GET /ingest/defaults (#160)", async () => {
    const fetchMock = stubFetch(200, { chunk_size: 400, chunk_overlap: 50 });

    await expect(api.ingestDefaults()).resolves.toEqual({ chunk_size: 400, chunk_overlap: 50 });
    expect(fetchMock.mock.calls[0][0]).toBe("/ingest/defaults");
  });
});

describe("knowledgeApi (#183)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reads the summary and the file list", async () => {
    // A fresh Response per call: a body can only be read once.
    const fetchMock = vi.fn().mockImplementation(
      async () =>
        new Response(JSON.stringify({ files: [] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await knowledgeApi.summary();
    await knowledgeApi.listFiles();

    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/knowledge/summary",
      "/knowledge/files",
    ]);
  });

  it("sends the file path as an encoded query parameter with paging", async () => {
    const fetchMock = stubFetch(200, {
      file_path: "notes/a b&c.md",
      total: 0,
      offset: 20,
      limit: 20,
      passages: [],
    });

    await knowledgeApi.passages("notes/a b&c.md", 20, 20);

    expect(fetchMock.mock.calls[0][0]).toBe(
      "/knowledge/files/passages?file_path=notes%2Fa+b%26c.md&offset=20&limit=20",
    );
  });
});
