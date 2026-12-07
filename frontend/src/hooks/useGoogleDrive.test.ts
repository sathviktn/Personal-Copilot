/**
 * Tests for the Google Drive hook's two #256 changes: it follows the
 * backend's `features.google_drive` flag (no request while off), and its
 * connect flow is the shared popup flow, so a working popup is no longer
 * reported as blocked.
 */
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { GoogleDriveStatus } from "../api/client";
import { useGoogleDrive } from "./useGoogleDrive";

const panelRef = { current: null };

describe("useGoogleDrive", () => {
  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("makes no request while Drive is off", async () => {
    vi.useFakeTimers();
    const status = vi.spyOn(api, "googleDriveStatus");
    const { result } = renderHook(() => useGoogleDrive(panelRef, vi.fn(), false));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5 * 60_000);
      await result.current.openModal();
      await result.current.connect();
    });

    expect(status).not.toHaveBeenCalled();
    expect(result.current.modalOpen).toBe(false);
  });

  it("connects through a popup it can actually use (the noopener bug)", async () => {
    vi.spyOn(api, "googleDriveStatus").mockResolvedValue({
      connected: false,
    } as unknown as GoogleDriveStatus);
    vi.spyOn(api, "googleDriveAuthUrl").mockResolvedValue({
      authorization_url: "https://accounts.example.test/drive",
    } as Awaited<ReturnType<typeof api.googleDriveAuthUrl>>);
    const popup = { opener: {} as unknown, location: { href: "about:blank" }, close: vi.fn() };
    const open = vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);
    const { result } = renderHook(() => useGoogleDrive(panelRef, vi.fn(), true));

    await act(() => result.current.connect());

    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(popup.opener).toBeNull();
    expect(popup.location.href).toBe("https://accounts.example.test/drive");
    expect(result.current.error).toBeNull();
  });
});
