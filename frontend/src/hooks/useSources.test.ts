/**
 * Tests for the multi-source dashboard hook.
 *
 * Covers: loading the list, adding a source, manually syncing, deleting,
 * and — the UX explicitly asked for — a toast fired the moment a source
 * transitions from "syncing" to "done" or "error" (not on every poll).
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { SourceListResponse, SourceSummary } from "../api/client";
import { useSources } from "./useSources";

function source(overrides: Partial<SourceSummary> = {}): SourceSummary {
  return {
    id: "source-1",
    type: "local",
    label: "My Notes",
    detail: "/Users/sat/notes",
    status: "idle",
    progress: 0,
    documents: 0,
    chunks: 0,
    error: null,
    last_synced_at: null,
    created_at: "2026-07-20T00:00:00Z",
    ...overrides,
  };
}

describe("useSources", () => {
  const pushToast = vi.fn();

  beforeEach(() => {
    pushToast.mockClear();
    vi.spyOn(api, "listSources").mockResolvedValue({
      sources: [],
    } satisfies SourceListResponse);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads sources on mount", async () => {
    vi.spyOn(api, "listSources").mockResolvedValue({
      sources: [source({ label: "First" })],
    });

    const { result } = renderHook(() => useSources(pushToast));

    await waitFor(() => expect(result.current.sources).toHaveLength(1));
    expect(result.current.sources[0]?.label).toBe("First");
  });

  it("adds a source and refreshes the list", async () => {
    const createSpy = vi
      .spyOn(api, "createSource")
      .mockResolvedValue(source({ status: "syncing" }));
    vi.spyOn(api, "listSources")
      .mockResolvedValueOnce({ sources: [] })
      .mockResolvedValue({ sources: [source({ status: "syncing" })] });

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(async () => {
      await result.current.addSource("My Notes", {
        type: "local",
        folder_path: "/Users/sat/notes",
      });
    });

    expect(createSpy).toHaveBeenCalledWith({
      label: "My Notes",
      source: { type: "local", folder_path: "/Users/sat/notes" },
    });
    await waitFor(() => expect(result.current.sources).toHaveLength(1));
  });

  it("syncs a source on demand", async () => {
    vi.spyOn(api, "listSources").mockResolvedValue({
      sources: [source()],
    });
    const syncSpy = vi.spyOn(api, "syncSource").mockResolvedValue(
      source({ status: "syncing" }),
    );

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));

    await act(async () => {
      await result.current.syncSource("source-1");
    });

    expect(syncSpy).toHaveBeenCalledWith("source-1");
  });

  it("deletes a source and removes it from the list", async () => {
    vi.spyOn(api, "listSources").mockResolvedValue({
      sources: [source()],
    });
    const deleteSpy = vi.spyOn(api, "deleteSource").mockResolvedValue(null);

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));

    await act(async () => {
      await result.current.deleteSource("source-1");
    });

    expect(deleteSpy).toHaveBeenCalledWith("source-1");
    expect(result.current.sources).toHaveLength(0);
  });

  it("reports a finished sync and a removal so the indexed files view can refresh (#183)", async () => {
    const onIndexChanged = vi.fn();
    vi.spyOn(api, "listSources")
      .mockResolvedValueOnce({ sources: [source({ status: "syncing" })] })
      .mockResolvedValue({ sources: [source({ status: "error", error: "gone" })] });
    vi.spyOn(api, "deleteSource").mockResolvedValue(null);

    const { result } = renderHook(() => useSources(pushToast, onIndexChanged));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));
    expect(onIndexChanged).not.toHaveBeenCalled();

    await act(async () => {
      await result.current.refresh();
    });
    // A failed sync can still have removed files, so it counts too.
    expect(onIndexChanged).toHaveBeenCalledTimes(1);

    await act(async () => {
      await result.current.refresh();
    });
    expect(onIndexChanged).toHaveBeenCalledTimes(1);

    await act(async () => {
      await result.current.deleteSource("source-1");
    });
    expect(onIndexChanged).toHaveBeenCalledTimes(2);
  });

  describe("idle network hygiene (#256)", () => {
    afterEach(() => {
      vi.useRealTimers();
    });

    it("loads once under StrictMode's double mount", async () => {
      vi.useFakeTimers();
      const list = vi.spyOn(api, "listSources").mockResolvedValue({ sources: [source()] });

      renderHook(() => useSources(pushToast), { reactStrictMode: true });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });

      expect(list).toHaveBeenCalledTimes(1);
    });

    it("polls every 2 s while a source syncs and every 30 s when idle", async () => {
      vi.useFakeTimers();
      const list = vi
        .spyOn(api, "listSources")
        .mockResolvedValueOnce({ sources: [source({ status: "syncing" })] })
        .mockResolvedValue({ sources: [source({ status: "done" })] });

      renderHook(() => useSources(pushToast));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(list).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(list).toHaveBeenCalledTimes(2);

      // Done now: the next poll waits the idle interval.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(29_999);
      });
      expect(list).toHaveBeenCalledTimes(2);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(list).toHaveBeenCalledTimes(3);
    });

    it("polls fast right after a sync starts, without waiting for the idle tick", async () => {
      vi.useFakeTimers();
      const list = vi
        .spyOn(api, "listSources")
        .mockResolvedValueOnce({ sources: [source({ status: "done" })] })
        .mockResolvedValue({ sources: [source({ status: "syncing" })] });
      vi.spyOn(api, "syncSource").mockResolvedValue(source({ status: "syncing" }));

      const { result } = renderHook(() => useSources(pushToast));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });

      await act(async () => {
        await result.current.syncSource("source-1");
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(list).toHaveBeenCalledTimes(2);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(list).toHaveBeenCalledTimes(3);
    });
  });

  it("toasts once when a source finishes syncing successfully", async () => {
    vi.spyOn(api, "listSources")
      .mockResolvedValueOnce({ sources: [source({ status: "syncing" })] })
      .mockResolvedValueOnce({
        sources: [source({ status: "done", documents: 3, chunks: 12 })],
      });

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));

    await act(async () => {
      await result.current.refresh();
    });

    expect(pushToast).toHaveBeenCalledTimes(1);
    expect(pushToast.mock.calls[0]?.[0]).toContain("My Notes");
    expect(pushToast.mock.calls[0]?.[0]).toContain("3 files, 12 chunks");
    expect(pushToast.mock.calls[0]?.[1]).toBe("success");
  });

  it("uses singular wording for exactly one file and one chunk", async () => {
    vi.spyOn(api, "listSources")
      .mockResolvedValueOnce({ sources: [source({ status: "syncing" })] })
      .mockResolvedValueOnce({
        sources: [source({ status: "done", documents: 1, chunks: 1 })],
      });

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));

    await act(async () => {
      await result.current.refresh();
    });

    expect(pushToast.mock.calls[0]?.[0]).toContain("1 file, 1 chunk).");
  });

  it("toasts an error tone when a source finishes with a failure", async () => {
    vi.spyOn(api, "listSources")
      .mockResolvedValueOnce({ sources: [source({ status: "syncing" })] })
      .mockResolvedValueOnce({
        sources: [
          source({ status: "error", error: "1 of 2 file(s) failed" }),
        ],
      });

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));

    await act(async () => {
      await result.current.refresh();
    });

    expect(pushToast).toHaveBeenCalledTimes(1);
    expect(pushToast.mock.calls[0]?.[1]).toBe("error");
  });

  it("does not toast again on repeated polls of an already-done source", async () => {
    vi.spyOn(api, "listSources")
      .mockResolvedValueOnce({ sources: [source({ status: "syncing" })] })
      .mockResolvedValue({ sources: [source({ status: "done" })] });

    const { result } = renderHook(() => useSources(pushToast));
    await waitFor(() => expect(result.current.sources).toHaveLength(1));

    await act(async () => {
      await result.current.refresh();
    });
    await act(async () => {
      await result.current.refresh();
    });

    expect(pushToast).toHaveBeenCalledTimes(1);
  });
});
