/**
 * Tests for the presentational toast stack that pairs with `useToasts`.
 *
 * Renders nothing when empty, one `role="status"` region per toast (so
 * screen readers announce them), and forwards click-to-dismiss by id.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Toast } from "../hooks/useToasts";
import { ToastStack } from "./ToastStack";

const toasts: Toast[] = [
  { id: "t1", message: "Sync finished", tone: "success" },
  { id: "t2", message: "Sync failed", tone: "error" },
  { id: "t3", message: "Heads up", tone: "info" },
];

describe("ToastStack", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders nothing when there are no toasts", () => {
    const { container } = render(<ToastStack toasts={[]} onDismiss={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders one status region per toast", () => {
    render(<ToastStack toasts={toasts} onDismiss={vi.fn()} />);

    const regions = screen.getAllByRole("status");
    expect(regions).toHaveLength(3);
    expect(regions[0]).toHaveTextContent("Sync finished");
    expect(regions[1]).toHaveTextContent("Sync failed");
    expect(regions[2]).toHaveTextContent("Heads up");
  });

  it("dismisses the clicked toast by id", async () => {
    const onDismiss = vi.fn();
    render(<ToastStack toasts={toasts} onDismiss={onDismiss} />);

    await userEvent.click(screen.getAllByRole("button", { name: "Dismiss notification" })[1]);

    expect(onDismiss).toHaveBeenCalledWith("t2");
  });
});
