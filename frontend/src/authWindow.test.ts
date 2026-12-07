/**
 * Tests for the one OAuth popup flow shared by Gmail and Google Drive (#256).
 *
 * The old Drive flow opened the tab with `"noopener,noreferrer"`. By spec
 * `window.open` then returns `null`, so the app always reported "popup
 * blocked" and never sent the tab to Google. These tests pin the fixed
 * pattern: open a blank tab with no feature string, cut `opener` by hand,
 * then point the tab at the authorization URL.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { openAuthWindow, PopupBlockedError } from "./authWindow";

/** A stand-in for the `Window` that `window.open` returns. */
function fakePopup() {
  return {
    opener: {} as unknown,
    location: { href: "about:blank" },
    close: vi.fn(),
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("openAuthWindow", () => {
  it("opens a blank tab without noopener, cuts the opener, then navigates", async () => {
    const popup = fakePopup();
    const open = vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);

    await openAuthWindow(async () => "https://accounts.example.test/auth");

    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(popup.opener).toBeNull();
    expect(popup.location.href).toBe("https://accounts.example.test/auth");
  });

  it("opens the tab before the URL request settles, so popup blockers allow it", async () => {
    const popup = fakePopup();
    const open = vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);
    let resolveUrl: (url: string) => void = () => {};
    const pending = openAuthWindow(
      () => new Promise<string>((resolve) => { resolveUrl = resolve; }),
    );

    expect(open).toHaveBeenCalledTimes(1);
    resolveUrl("https://accounts.example.test/auth");
    await pending;
    expect(popup.location.href).toBe("https://accounts.example.test/auth");
  });

  it("throws PopupBlockedError when the browser really blocks the tab", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    const authUrl = vi.fn(async () => "https://accounts.example.test/auth");

    await expect(openAuthWindow(authUrl)).rejects.toBeInstanceOf(PopupBlockedError);
    expect(authUrl).not.toHaveBeenCalled();
  });

  it("closes the tab and rethrows when the URL request fails", async () => {
    const popup = fakePopup();
    vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);

    await expect(
      openAuthWindow(async () => {
        throw new Error("backend down");
      }),
    ).rejects.toThrow("backend down");
    expect(popup.close).toHaveBeenCalledTimes(1);
  });
});
