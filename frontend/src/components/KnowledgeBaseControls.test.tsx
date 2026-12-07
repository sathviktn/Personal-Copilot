/**
 * Regression tests for the sidebar Knowledge base controls (wiki compile + folder watcher).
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
import { IDLE_POLL_INTERVAL_MS } from "../polling";
import { KnowledgeBaseControls } from "./KnowledgeBaseControls";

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

describe("KnowledgeBaseControls", () => {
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

    render(<KnowledgeBaseControls />);

    expect(await screen.findByText("Knowledge base status unavailable")).toBeVisible();

    await userEvent.click(screen.getByTitle("Refresh status"));

    await waitFor(() =>
      expect(
        screen.queryByText("Knowledge base status unavailable"),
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

    render(<KnowledgeBaseControls />);

    expect(await screen.findByTitle("Refresh status")).toBeVisible();

    await userEvent.click(screen.getByTitle("Refresh status"));

    expect(await screen.findByText("Knowledge base status unavailable")).toBeVisible();
  });

  it("names the panel for what it does, not an internal milestone (#159)", async () => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<KnowledgeBaseControls />);

    expect(
      await screen.findByRole("heading", { name: "Knowledge base" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Refresh status" })).toBeVisible();
  });

  it("reports a failed action without milestone jargon", async () => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);
    // A non-Error rejection exercises the generic fallback message.
    vi.spyOn(api, "compileWiki").mockRejectedValue("boom");

    render(<KnowledgeBaseControls />);
    await userEvent.click(await screen.findByRole("button", { name: /Compile wiki/ }));

    expect(await screen.findByText("Action failed")).toBeVisible();
  });

  it("does not show google drive controls while the feature is gated off", async () => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<KnowledgeBaseControls />);

    expect(await screen.findByText("Knowledge base")).toBeVisible();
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

    render(<KnowledgeBaseControls />);

    await vi.advanceTimersByTimeAsync(IDLE_POLL_INTERVAL_MS);

    expect(api.wikiStatus).toHaveBeenCalledTimes(1);

    await Promise.resolve(resolveWikiStatus(wikiStatus));
    await vi.advanceTimersByTimeAsync(IDLE_POLL_INTERVAL_MS);

    expect(api.wikiStatus).toHaveBeenCalledTimes(2);
  });

  describe("idle network hygiene (#256)", () => {
    it("polls every 3 s while a wiki compile runs and every 30 s when idle", async () => {
      vi.useFakeTimers();
      const wiki = vi
        .spyOn(api, "wikiStatus")
        .mockResolvedValueOnce({ ...wikiStatus, state: "running" })
        .mockResolvedValue(wikiStatus);
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

      render(<KnowledgeBaseControls />);
      await vi.advanceTimersByTimeAsync(0);
      expect(wiki).toHaveBeenCalledTimes(1);

      // Compile running: the next poll comes 3 s later.
      await vi.advanceTimersByTimeAsync(3000);
      expect(wiki).toHaveBeenCalledTimes(2);

      // Now idle: nothing for almost 30 s, then one poll.
      await vi.advanceTimersByTimeAsync(IDLE_POLL_INTERVAL_MS - 1);
      expect(wiki).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(1);
      expect(wiki).toHaveBeenCalledTimes(3);
    });

    it("polls fast while the watcher keeps reporting new file events", async () => {
      vi.useFakeTimers();
      vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
      const watcher = vi
        .spyOn(api, "watcherStatus")
        .mockResolvedValueOnce({ ...watcherStatus, state: "running", last_event_path: "a.md" })
        .mockResolvedValueOnce({ ...watcherStatus, state: "running", last_event_path: "b.md" })
        .mockResolvedValue({ ...watcherStatus, state: "running", last_event_path: "b.md" });

      render(<KnowledgeBaseControls />);
      await vi.advanceTimersByTimeAsync(0);
      await vi.advanceTimersByTimeAsync(3000);
      expect(watcher).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(3000);
      expect(watcher).toHaveBeenCalledTimes(3);

      // Same event path twice in a row: the watcher is quiet, so slow down.
      await vi.advanceTimersByTimeAsync(3000);
      expect(watcher).toHaveBeenCalledTimes(3);
    });
  });

  describe("Google Drive (#256: one connect flow)", () => {
    it("shows the Drive button only when the shell passes the Drive flow, and uses it", async () => {
      vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);
      const connect = vi.fn(async () => undefined);
      const open = vi.spyOn(window, "open");

      render(
        <KnowledgeBaseControls googleDrive={{ connect, busy: null, error: null }} />,
      );

      await userEvent.click(
        await screen.findByRole("button", { name: /Connect Google Drive/ }),
      );
      expect(connect).toHaveBeenCalledTimes(1);
      // The panel no longer opens its own window: the shared flow does.
      expect(open).not.toHaveBeenCalled();
    });

    it("shows the Drive flow's error under the panel", async () => {
      vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

      render(
        <KnowledgeBaseControls
          googleDrive={{ connect: vi.fn(), busy: null, error: "Popup blocker blocked the connection window." }}
        />,
      );

      expect(await screen.findByText(/Popup blocker blocked/)).toBeVisible();
    });
  });

  it("hints next to Compile wiki when raw documents changed since the last compile (#52)", async () => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue({
      ...wikiStatus,
      state: "done",
      stale: true,
      raw_updated_at: "2026-12-03T05:00:00+00:00",
      wiki_updated_at: "2026-12-01T05:00:00+00:00",
    });
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<KnowledgeBaseControls />);

    const hint = await screen.findByRole("note");
    expect(hint).toHaveTextContent("Wiki is out of date");
    expect(hint).toHaveTextContent("documents changed since the last compile");
  });

  it("says the wiki was never built when there are documents but no wiki", async () => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue({
      ...wikiStatus,
      stale: true,
      raw_updated_at: "2026-12-03T05:00:00+00:00",
      wiki_updated_at: null,
    });
    vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

    render(<KnowledgeBaseControls />);

    expect(await screen.findByRole("note")).toHaveTextContent("not compiled yet");
  });

  it("shows no hint when the wiki is fresh, unknown, or compiling", async () => {
    for (const status of [
      { ...wikiStatus, stale: false },
      { ...wikiStatus, stale: null },
      { ...wikiStatus, state: "running" as const, stale: true },
    ]) {
      vi.spyOn(api, "wikiStatus").mockResolvedValue(status);
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);
      render(<KnowledgeBaseControls />);
      await screen.findAllByText(status.state);
      expect(screen.queryByRole("note")).not.toBeInTheDocument();
      cleanup();
    }
  });

  describe("Indexed files entry (#183)", () => {
    it("shows the summary and opens the indexed files view", async () => {
      vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);
      const onOpenIndexedFiles = vi.fn();

      render(
        <KnowledgeBaseControls
          indexedSummary="8 files, 46 passages, wiki up to date"
          onOpenIndexedFiles={onOpenIndexedFiles}
          indexedFilesActive
        />,
      );

      const button = await screen.findByRole("button", { name: /Indexed files/ });
      expect(button).toHaveTextContent("8 files, 46 passages, wiki up to date");
      expect(button).toHaveAttribute("aria-current", "page");
      await userEvent.click(button);
      expect(onOpenIndexedFiles).toHaveBeenCalledTimes(1);
    });

    it("has no indexed files button unless the shell offers the view", async () => {
      vi.spyOn(api, "wikiStatus").mockResolvedValue(wikiStatus);
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);

      render(<KnowledgeBaseControls />);

      expect(await screen.findByText("Knowledge base")).toBeVisible();
      expect(screen.queryByRole("button", { name: /Indexed files/ })).not.toBeInTheDocument();
    });

    it("reports once when a compile it saw running finishes", async () => {
      vi.spyOn(api, "wikiStatus")
        .mockResolvedValueOnce({ ...wikiStatus, state: "running" })
        .mockResolvedValue({ ...wikiStatus, state: "done", pages: 3 });
      vi.spyOn(api, "watcherStatus").mockResolvedValue(watcherStatus);
      const onWikiFinished = vi.fn();

      render(<KnowledgeBaseControls onWikiFinished={onWikiFinished} />);
      expect(await screen.findByText("running")).toBeVisible();
      expect(onWikiFinished).not.toHaveBeenCalled();

      await userEvent.click(screen.getByTitle("Refresh status"));
      await waitFor(() => expect(onWikiFinished).toHaveBeenCalledTimes(1));

      await userEvent.click(screen.getByTitle("Refresh status"));
      await screen.findByText(/3 pages/);
      expect(onWikiFinished).toHaveBeenCalledTimes(1);
    });
  });
});
