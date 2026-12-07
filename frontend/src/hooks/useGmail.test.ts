/**
 * Failure-path tests for the Gmail settings hook (#82).
 *
 * The happy paths are pinned through `GmailCard.test.tsx`; these cover the
 * branches a user only meets on a bad day: a popup blocker, the OAuth URL
 * request failing (the blank tab must not be left open), a status probe
 * failing for a reason other than "disabled", and `DELETE /gmail` failing.
 */
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "../api/client";
import type { GmailStatus } from "../api/client";
import { disconnectToast, useGmail } from "./useGmail";

const notConnected: GmailStatus = {
  connected: false,
  reason: "not_connected",
  token_path: ".local/gmail-token.json",
  sync: {
    status: "idle",
    history_id_present: false,
    last_full_sync_at: null,
    last_partial_sync_at: null,
    last_error: null,
    is_syncing: false,
  },
};

describe("useGmail", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("reports a blocked popup without requesting an OAuth URL", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(notConnected);
    const authUrl = vi.spyOn(api, "gmailAuthUrl");
    vi.spyOn(window, "open").mockReturnValue(null);
    const { result } = renderHook(() => useGmail(vi.fn()));
    // Let the mount-time status probe land first, as it does for a user.
    await waitFor(() => expect(result.current.status).not.toBeNull());

    await act(() => result.current.connect());

    expect(result.current.error).toMatch(/popup blocker/i);
    expect(authUrl).not.toHaveBeenCalled();
  });

  it("closes the blank tab when the OAuth URL request fails", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(notConnected);
    vi.spyOn(api, "gmailAuthUrl").mockRejectedValue(
      new ApiError("400 Missing Gmail OAuth config: GOOGLE_CLIENT_ID", 400, null),
    );
    const popup = { location: { href: "" }, opener: {}, close: vi.fn() };
    vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);
    const { result } = renderHook(() => useGmail(vi.fn()));
    await waitFor(() => expect(result.current.status).not.toBeNull());

    await act(() => result.current.connect());

    expect(popup.close).toHaveBeenCalledTimes(1);
    expect(result.current.error).toMatch(/GOOGLE_CLIENT_ID/);
  });

  it("surfaces a non-404 status failure as an error, not as disabled", async () => {
    vi.spyOn(api, "gmailStatus").mockRejectedValue(new Error("offline"));
    const { result } = renderHook(() => useGmail(vi.fn()));

    await waitFor(() => expect(result.current.error).toBe("offline"));
    expect(result.current.disabled).toBe(false);
  });

  it("toasts an error when DELETE /gmail fails", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(notConnected);
    vi.spyOn(api, "gmailDisconnect").mockRejectedValue(new Error("500 boom"));
    const onToast = vi.fn();
    const { result } = renderHook(() => useGmail(onToast));

    await act(() => result.current.disconnect());

    expect(onToast).toHaveBeenCalledWith("500 boom", "error");
    expect(result.current.busy).toBeNull();
  });

  it("says Gmail is not connected when Sync now answers that 409 (#141)", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(notConnected);
    vi.spyOn(api, "gmailSyncNow").mockRejectedValue(
      new ApiError("409 Gmail is not connected", 409, { detail: "Gmail is not connected" }),
    );
    const onToast = vi.fn();
    const { result } = renderHook(() => useGmail(onToast));

    await act(() => result.current.syncNow());

    expect(onToast).toHaveBeenCalledWith("Gmail is not connected", "info");
    expect(onToast).not.toHaveBeenCalledWith("A Gmail sync is already running", "info");
  });

  it("re-probes status when the window regains focus (back from OAuth tab)", async () => {
    const status = vi.spyOn(api, "gmailStatus").mockResolvedValue(notConnected);
    renderHook(() => useGmail(vi.fn()));
    await waitFor(() => expect(status).toHaveBeenCalledTimes(1));

    window.dispatchEvent(new Event("focus"));

    await waitFor(() => expect(status).toHaveBeenCalledTimes(2));
  });

  it("makes no request and adds no focus listener while Gmail is off (#256)", async () => {
    const status = vi.spyOn(api, "gmailStatus").mockResolvedValue(notConnected);
    const listen = vi.spyOn(window, "addEventListener");
    const { result } = renderHook(() => useGmail(vi.fn(), false));

    window.dispatchEvent(new Event("focus"));
    await new Promise((resolve) => setTimeout(resolve, 20));

    expect(status).not.toHaveBeenCalled();
    expect(listen.mock.calls.some(([type]) => type === "focus")).toBe(false);
    // The card still explains how to turn Gmail on.
    expect(result.current.disabled).toBe(true);
  });

  it("summarises a clean disconnect as success", () => {
    expect(
      disconnectToast({
        revoked: true,
        revoke_error: null,
        facts_deleted: 1,
        reminders_deleted: 1,
        token_deleted: true,
      }),
    ).toEqual(["Gmail disconnected. Deleted 1 bills and 1 reminders.", "success"]);
  });
});
