/**
 * Regression tests for the Phase 2 sidebar controls.
 *
 * These tests cover polling edge cases that are hard to see manually:
 * transient API failures should not leave stale error text once later
 * status polls succeed.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { WatcherStatus, WikiStatus } from "../api/client";
import { Phase2Controls } from "./Phase2Controls";

const wikiStatus: WikiStatus = {
  state: "idle",
  pages: 0,
  chunks: 0,
  last_compiled_at: null,
  error: null,
};

const watcherStatus: WatcherStatus = {
  state: "idle",
  folder_path: "./workspace",
  last_event_path: null,
  error: null,
};

describe("Phase2Controls", () => {
  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("clears transient status errors after a successful refresh", async () => {
    vi.spyOn(api, "wikiStatus")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(wikiStatus);
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<Phase2Controls />);

    expect(await screen.findByText("Phase 2 status unavailable")).toBeVisible();

    await userEvent.click(screen.getByTitle("Refresh Phase 2 status"));

    await waitFor(() =>
      expect(
        screen.queryByText("Phase 2 status unavailable"),
      ).not.toBeInTheDocument(),
    );
  });

  it("shows an error when manual refresh fails", async () => {
    vi.spyOn(api, "wikiStatus")
      .mockResolvedValueOnce(wikiStatus)
      .mockRejectedValueOnce(new Error("offline"));
    vi.spyOn(api, "watcherStatus")
      .mockResolvedValueOnce(watcherStatus)
      .mockResolvedValue(watcherStatus);

    render(<Phase2Controls />);

    expect(await screen.findByTitle("Refresh Phase 2 status")).toBeVisible();

    await userEvent.click(screen.getByTitle("Refresh Phase 2 status"));

    expect(await screen.findByText("Phase 2 status unavailable")).toBeVisible();
  });

  it("does not show google drive controls while the feature is gated off", async () => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<Phase2Controls />);

    expect(await screen.findByText("Phase 2")).toBeVisible();
    expect(screen.queryByText("Google Drive")).not.toBeInTheDocument();
  });

  it("waits for a status poll to finish before scheduling the next poll", async () => {
    vi.useFakeTimers();
    let resolveWikiStatus: (status: WikiStatus) => void = () => undefined;
    vi.spyOn(api, "wikiStatus").mockImplementation(
      () =>
        new Promise<WikiStatus>((resolve) => {
          resolveWikiStatus = resolve;
        }),
    );
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<Phase2Controls />);

    await vi.advanceTimersByTimeAsync(3000);

    expect(api.wikiStatus).toHaveBeenCalledTimes(1);

    await Promise.resolve(resolveWikiStatus(wikiStatus));
    await vi.advanceTimersByTimeAsync(3000);

    expect(api.wikiStatus).toHaveBeenCalledTimes(2);
  });
});
