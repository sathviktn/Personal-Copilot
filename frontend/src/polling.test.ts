/**
 * Regression tests for async polling helpers.
 *
 * Poll loops should be sequential: local API calls can take longer than the
 * interval while Ollama or pgvector are busy, and the frontend must not pile up
 * overlapping requests against the backend.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { startSequentialPolling } from "./polling";

describe("startSequentialPolling", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("waits for the current poll to settle before scheduling the next one", async () => {
    vi.useFakeTimers();
    let resolvePoll: () => void = () => undefined;
    const poll = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolvePoll = resolve;
        }),
    );

    const stop = startSequentialPolling(poll, 3000);

    await vi.advanceTimersByTimeAsync(3000);

    expect(poll).toHaveBeenCalledTimes(1);

    resolvePoll();
    await vi.advanceTimersByTimeAsync(3000);

    expect(poll).toHaveBeenCalledTimes(2);
    stop();
  });

  it("does not schedule more polls after cancellation", async () => {
    vi.useFakeTimers();
    let resolvePoll: () => void = () => undefined;
    const poll = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolvePoll = resolve;
        }),
    );

    const stop = startSequentialPolling(poll, 3000);
    stop();
    resolvePoll();
    await vi.advanceTimersByTimeAsync(3000);

    expect(poll).toHaveBeenCalledTimes(1);
  });

  it("continues polling after a rejected tick", async () => {
    vi.useFakeTimers();
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const poll = vi
      .fn<() => Promise<void>>()
      .mockRejectedValueOnce(new Error("temporary failure"))
      .mockResolvedValue(undefined);

    const stop = startSequentialPolling(poll, 3000);

    await vi.advanceTimersByTimeAsync(3000);

    expect(poll).toHaveBeenCalledTimes(2);
    stop();
  });
});
