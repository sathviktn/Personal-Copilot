/**
 * Tests for the admin page's one-read hook (#185): load on mount, reload on
 * demand, errors through the page's describer, late answers dropped.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useAdminQuery } from "./useAdminQuery";

const describe_ = (error: unknown) => `described: ${String(error)}`;

describe("useAdminQuery", () => {
  it("loads once on mount and again on reload", async () => {
    const load = vi.fn().mockResolvedValueOnce("first").mockResolvedValueOnce("second");
    const { result } = renderHook(() => useAdminQuery(load, describe_));

    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.data).toBe("first"));
    expect(result.current.loading).toBe(false);

    act(() => result.current.reload());
    await waitFor(() => expect(result.current.data).toBe("second"));
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("reports a failure through the describer", async () => {
    const load = vi.fn().mockRejectedValue("boom");
    const { result } = renderHook(() => useAdminQuery(load, describe_));

    await waitFor(() => expect(result.current.error).toBe("described: boom"));
    expect(result.current.data).toBeNull();
    expect(result.current.loading).toBe(false);
  });

  it("drops an answer that arrives after unmount", async () => {
    let finish: (value: string) => void = () => undefined;
    const load = vi.fn(() => new Promise<string>((resolve) => (finish = resolve)));
    const { result, unmount } = renderHook(() => useAdminQuery(load, describe_));

    unmount();
    await act(async () => finish("late"));

    expect(result.current.data).toBeNull();
  });
});
