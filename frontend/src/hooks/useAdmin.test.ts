/**
 * Tests for the admin page's unlock hook (#185).
 *
 * Covers the token rules in docs/security.md §8: nothing is sent until the
 * owner submits a token; the probe's 404 and 401 become plain wording; the
 * token is held in React state only (no `localStorage`/`sessionStorage`
 * write) and Lock forgets it; a later 401/404 locks the page again.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminApi, AdminStats } from "../api/admin";
import { ApiError, api } from "../api/client";
import { useAdmin } from "./useAdmin";

// `adminApi` is a plain export, so it is replaced through the module mock.
const adminApiMock = vi.hoisted(() => vi.fn());
vi.mock("../api/admin", async (original) => ({
  ...(await original<typeof import("../api/admin")>()),
  adminApi: adminApiMock,
}));

const TYPED = "typed-value-for-tests-0185";

const STATS: AdminStats = {
  conversations: 1,
  messages: 2,
  sources: 0,
  chunks: { raw: 3 },
  files: { raw: 1 },
  email_facts: 0,
  reminders: 0,
  traces: 1,
  jobs: { ingest: "idle", wiki: "idle", watcher: "idle" },
};

/** Replace `adminApi` with one whose `stats` does what `stats` says. */
function stubAdmin(stats: () => Promise<AdminStats>) {
  const bound = { stats: vi.fn(stats) } as unknown as AdminApi;
  adminApiMock.mockReturnValue(bound);
  return adminApiMock;
}

beforeEach(() => {
  adminApiMock.mockReset();
  vi.spyOn(api, "listSources").mockResolvedValue({ sources: [] });
  vi.spyOn(api, "wikiStatus").mockResolvedValue({
    state: "idle",
    pages: 0,
    chunks: 0,
    last_compiled_at: null,
    error: null,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useAdmin", () => {
  it("starts locked and calls nothing until a token is submitted", () => {
    const factory = stubAdmin(async () => STATS);

    const { result } = renderHook(() => useAdmin());

    expect(result.current.unlocked).toBe(false);
    expect(factory).not.toHaveBeenCalled();
  });

  it.each([
    [404, /not available/i],
    [401, /token is not right/i],
  ])("stays locked with plain wording on a %i probe", async (status, wording) => {
    stubAdmin(async () => {
      throw new ApiError(`${status} x`, status, null);
    });
    const { result } = renderHook(() => useAdmin());

    await act(() => result.current.unlock(TYPED));

    expect(result.current.unlocked).toBe(false);
    expect(result.current.error).toMatch(wording);
    expect(result.current.error).not.toContain(TYPED);
  });

  it("unlocks on a good probe without writing to browser storage", async () => {
    const factory = stubAdmin(async () => STATS);
    const local = vi.spyOn(Storage.prototype, "setItem");
    const { result } = renderHook(() => useAdmin());

    await act(() => result.current.unlock(TYPED));

    expect(factory).toHaveBeenCalledWith(TYPED);
    expect(result.current.unlocked).toBe(true);
    expect(result.current.stats).toEqual(STATS);
    expect(result.current.error).toBeNull();
    expect(local).not.toHaveBeenCalled();
  });

  it("ignores a blank token", async () => {
    const factory = stubAdmin(async () => STATS);
    const { result } = renderHook(() => useAdmin());

    await act(() => result.current.unlock("   "));

    expect(factory).not.toHaveBeenCalled();
    expect(result.current.unlocked).toBe(false);
  });

  it("forgets the token on lock", async () => {
    stubAdmin(async () => STATS);
    const { result } = renderHook(() => useAdmin());
    await act(() => result.current.unlock(TYPED));

    act(() => result.current.lock());

    expect(result.current.unlocked).toBe(false);
    expect(result.current.admin).toBeNull();
    expect(result.current.stats).toBeNull();
  });

  it("locks again when a later call says the token or API is gone", async () => {
    stubAdmin(async () => STATS);
    const { result } = renderHook(() => useAdmin());
    await act(() => result.current.unlock(TYPED));

    let message = "";
    act(() => {
      message = result.current.describeError(new ApiError("401 Invalid admin token", 401, null));
    });

    await waitFor(() => expect(result.current.unlocked).toBe(false));
    expect(message).toMatch(/token is not right/i);
    expect(result.current.error).toMatch(/token is not right/i);
  });

  it("describes other errors without locking", async () => {
    stubAdmin(async () => STATS);
    const { result } = renderHook(() => useAdmin());
    await act(() => result.current.unlock(TYPED));

    const message = result.current.describeError(
      new ApiError("409 Cannot reset while a job is running: ingest", 409, {
        detail: "Cannot reset while a job is running: ingest",
      }),
    );

    expect(message).toBe("Cannot reset while a job is running: ingest");
    expect(result.current.unlocked).toBe(true);
  });
});
