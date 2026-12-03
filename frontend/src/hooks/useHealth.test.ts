/**
 * Tests for the dependency-health polling hook.
 *
 * Covers the three behaviours the sidebar `HealthDot` relies on: `null`
 * before the first probe resolves, the backend payload once it does, a
 * synthetic all-down response when the probe throws (backend unreachable),
 * and re-probing on the 30-second interval until unmount.
 */
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { HealthResponse } from "../api/client";
import { useHealth } from "./useHealth";

const healthy: HealthResponse = {
  status: "ok",
  version: "0.6.0",
  ollama: true,
  db: true,
};

describe("useHealth", () => {
  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("returns null until the first probe resolves, then the response", async () => {
    vi.spyOn(api, "health").mockResolvedValue(healthy);

    const { result } = renderHook(() => useHealth());

    // The probe is async, so the very first render has no data yet.
    expect(result.current).toBeNull();
    await waitFor(() => expect(result.current).toEqual(healthy));
  });

  it("reports everything as down when the probe throws", async () => {
    vi.spyOn(api, "health").mockRejectedValue(new Error("offline"));

    const { result } = renderHook(() => useHealth());

    await waitFor(() =>
      expect(result.current).toEqual({
        status: "down",
        version: "?",
        ollama: false,
        db: false,
      }),
    );
  });

  it("re-probes every 30 seconds and stops after unmount", async () => {
    vi.useFakeTimers();
    const health = vi.spyOn(api, "health").mockResolvedValue(healthy);

    const { unmount } = renderHook(() => useHealth());
    expect(health).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(health).toHaveBeenCalledTimes(2);

    // Unmount clears the interval: no further probes however long we wait.
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000);
    });
    expect(health).toHaveBeenCalledTimes(2);
  });

  it("ignores a probe that resolves after unmount", async () => {
    let resolve: (value: HealthResponse) => void = () => {};
    vi.spyOn(api, "health").mockReturnValue(
      new Promise<HealthResponse>((r) => {
        resolve = r;
      }),
    );
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});

    const { result, unmount } = renderHook(() => useHealth());
    unmount();
    // The `cancelled` flag must swallow this late result without a
    // state-update-on-unmounted-component warning.
    await act(async () => resolve(healthy));

    expect(result.current).toBeNull();
    expect(errors).not.toHaveBeenCalled();
  });
});
