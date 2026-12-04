/**
 * Tests for the admin API module (#185): the one file allowed to call
 * `/admin/*` (backend/tests/test_admin_api.py enforces that).
 *
 * Pins the token rules from docs/security.md §8: the typed token travels
 * only in the `X-Admin-Token` header, never in a URL or query string, and
 * never in an error message; 404 and 401 reach the caller as `ApiError`
 * statuses so the page can word "not available" and "wrong token".
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "./client";
import { ADMIN_TOKEN_HEADER, adminApi } from "./admin";

/** A typed value standing in for the owner's token (not a real credential). */
const TYPED = "typed-value-for-tests-0185";

/** Stub `fetch` with one JSON reply; return the mock to inspect calls. */
function stubFetch(status: number, body: unknown) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** URL and headers of the `n`th fetch call. */
function call(fetchMock: ReturnType<typeof stubFetch>, n = 0): { url: string; headers: Headers; method: string } {
  const [url, init] = fetchMock.mock.calls[n] as unknown as [string, RequestInit];
  return { url, headers: new Headers(init.headers), method: init.method ?? "GET" };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("adminApi", () => {
  it("sends the token only as the X-Admin-Token header", async () => {
    const fetchMock = stubFetch(200, { conversations: 0 });

    await adminApi(TYPED).stats();

    const { url, headers } = call(fetchMock);
    expect(ADMIN_TOKEN_HEADER).toBe("X-Admin-Token");
    expect(headers.get("X-Admin-Token")).toBe(TYPED);
    expect(url).toBe("/admin/stats");
    expect(url).not.toContain(TYPED);
  });

  it("builds every read with query parameters but never the token", async () => {
    const fetchMock = stubFetch(200, {});
    const admin = adminApi(TYPED);

    await admin.conversations(25, 50);
    await admin.conversation("c-1");
    await admin.files();
    await admin.chunks("notes/a b.md", "wiki");
    await admin.traces(100);
    await admin.trace("t-1");
    await admin.config();

    const urls = fetchMock.mock.calls.map((_, n) => call(fetchMock, n).url);
    expect(urls).toEqual([
      "/admin/conversations?limit=25&offset=50",
      "/admin/conversations/c-1",
      "/admin/files",
      "/admin/chunks?file_path=notes%2Fa+b.md&namespace=wiki&limit=500",
      "/admin/traces?limit=100",
      "/admin/traces/t-1",
      "/admin/config",
    ]);
    for (const url of urls) expect(url).not.toContain(TYPED);
  });

  it("uses the destructive routes with their methods", async () => {
    const fetchMock = stubFetch(200, {});
    const admin = adminApi(TYPED);

    await admin.clearConversations();
    await admin.clearIndex("raw");
    await admin.clearReminders();
    await admin.reset();

    const calls = fetchMock.mock.calls.map((_, n) => call(fetchMock, n));
    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      "DELETE /admin/conversations",
      "DELETE /admin/index?namespace=raw",
      "DELETE /admin/reminders",
      "POST /admin/reset",
    ]);
    for (const c of calls) expect(c.headers.get("X-Admin-Token")).toBe(TYPED);
  });

  it.each([
    [404, { detail: "Not Found" }],
    [401, { detail: "Invalid admin token" }],
    [409, { detail: "Cannot reset while a job is running: ingest" }],
  ])("rejects with an ApiError carrying status %i and no token", async (status, body) => {
    stubFetch(status, body);

    const error = await adminApi(TYPED).stats().catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(status);
    expect((error as ApiError).message).not.toContain(TYPED);
  });
});
