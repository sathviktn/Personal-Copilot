/**
 * Regression tests for async polling helpers.
 *
 * Poll loops should be sequential: local API calls can take longer than the
 * interval while Ollama or pgvector are busy, and the frontend must not pile up
 * overlapping requests against the backend.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { IDLE_POLL_INTERVAL_MS, startSequentialPolling } from "./polling";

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
    await vi.advanceTimersByTimeAsync(0); // the first poll starts (#256: deferred)
    stop(); // while it is still in flight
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

/** Pretend the tab was hidden or shown, and tell listeners (#256). */
function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { configurable: true, value: state });
  document.dispatchEvent(new Event("visibilitychange"));
}

describe("startSequentialPolling: idle hygiene (#256)", () => {
  afterEach(() => {
    setVisibility("visible");
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("defers the first poll, so a mount that is undone at once makes no request", async () => {
    // React StrictMode mounts, unmounts and mounts again in development.
    vi.useFakeTimers();
    const poll = vi.fn().mockResolvedValue(undefined);

    startSequentialPolling(poll, 1000)();
    const stop = startSequentialPolling(poll, 1000);
    await vi.advanceTimersByTimeAsync(0);

    expect(poll).toHaveBeenCalledTimes(1);
    stop();
  });

  it("reads the interval after every poll, so it can follow what is running", async () => {
    vi.useFakeTimers();
    let busy = true;
    const poll = vi.fn().mockResolvedValue(undefined);

    const stop = startSequentialPolling(poll, () => (busy ? 2_000 : IDLE_POLL_INTERVAL_MS));
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(poll).toHaveBeenCalledTimes(2); // fast while busy

    busy = false;
    await vi.advanceTimersByTimeAsync(2_000);
    expect(poll).toHaveBeenCalledTimes(3); // the tick already scheduled at 2 s
    await vi.advanceTimersByTimeAsync(IDLE_POLL_INTERVAL_MS - 1);
    expect(poll).toHaveBeenCalledTimes(3); // then slow
    await vi.advanceTimersByTimeAsync(1);
    expect(poll).toHaveBeenCalledTimes(4);
    stop();
  });

  it("pauses while the tab is hidden and polls once when it is shown again", async () => {
    vi.useFakeTimers();
    const poll = vi.fn().mockResolvedValue(undefined);
    const stop = startSequentialPolling(poll, 1_000);
    await vi.advanceTimersByTimeAsync(0);
    expect(poll).toHaveBeenCalledTimes(1);

    setVisibility("hidden");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(poll).toHaveBeenCalledTimes(1);

    setVisibility("visible");
    await vi.advanceTimersByTimeAsync(0);
    expect(poll).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(poll).toHaveBeenCalledTimes(3); // and the rhythm resumes
    stop();
  });

  it("wake() polls now instead of waiting out a slow interval", async () => {
    vi.useFakeTimers();
    const poll = vi.fn().mockResolvedValue(undefined);
    const stop = startSequentialPolling(poll, IDLE_POLL_INTERVAL_MS);
    await vi.advanceTimersByTimeAsync(0);

    stop.wake();
    await vi.advanceTimersByTimeAsync(0);

    expect(poll).toHaveBeenCalledTimes(2);
    stop();
  });

  it("wake() during a poll runs one more poll after it settles, not two at once", async () => {
    vi.useFakeTimers();
    let settle: () => void = () => undefined;
    const poll = vi.fn(() => new Promise<void>((resolve) => (settle = resolve)));
    const stop = startSequentialPolling(poll, IDLE_POLL_INTERVAL_MS);
    await vi.advanceTimersByTimeAsync(0);

    stop.wake();
    await vi.advanceTimersByTimeAsync(0);
    expect(poll).toHaveBeenCalledTimes(1);
    settle();
    await vi.advanceTimersByTimeAsync(0);

    expect(poll).toHaveBeenCalledTimes(2);
    stop();
  });

  it("stop() also stops listening for the tab being shown", async () => {
    vi.useFakeTimers();
    const poll = vi.fn().mockResolvedValue(undefined);
    const stop = startSequentialPolling(poll, 1_000);
    await vi.advanceTimersByTimeAsync(0);
    setVisibility("hidden");
    stop();

    setVisibility("visible");
    await vi.advanceTimersByTimeAsync(5_000);

    expect(poll).toHaveBeenCalledTimes(1);
  });
});
