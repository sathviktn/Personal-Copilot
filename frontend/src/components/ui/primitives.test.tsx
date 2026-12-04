/**
 * Tests for the shared UI primitives (`ui/Button.tsx`, `ui/Badge.tsx`,
 * `ui/styles.ts`): safe defaults (a button never submits a form by
 * accident), accessible names on icon-only buttons, token-only class
 * recipes, and the relevance meter's score-to-segments mapping.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Badge, RelevanceMeter } from "./Badge";
import { Button, IconButton } from "./Button";
import {
  badgeClass,
  buttonClass,
  cardClass,
  cx,
  dialogPanelClass,
  iconButtonClass,
  inputClass,
  relevanceSegments,
  skeletonClass,
} from "./styles";

afterEach(cleanup);

describe("Button", () => {
  it("defaults to type=button so it never submits a surrounding form", () => {
    const onSubmit = vi.fn((event: Event) => event.preventDefault());
    render(
      <form onSubmit={(event) => onSubmit(event.nativeEvent)}>
        <Button>Save</Button>
      </form>,
    );
    const button = screen.getByRole("button", { name: "Save" });
    expect(button).toHaveAttribute("type", "button");
    fireEvent.click(button);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("passes props through and applies the variant recipe", () => {
    const onClick = vi.fn();
    render(
      <Button variant="primary" onClick={onClick} icon={<svg data-testid="icon" />} className="w-full">
        Send
      </Button>,
    );
    const button = screen.getByRole("button", { name: "Send" });
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledOnce();
    expect(button).toHaveClass("bg-accent", "text-accent-contrast", "w-full");
    expect(screen.getByTestId("icon")).toBeInTheDocument();
  });

  it("can be disabled", () => {
    render(<Button disabled>Send</Button>);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });
});

describe("IconButton", () => {
  it("is named by its aria-label and shows it as a tooltip", () => {
    render(<IconButton aria-label="Collapse sidebar">x</IconButton>);
    const button = screen.getByRole("button", { name: "Collapse sidebar" });
    expect(button).toHaveAttribute("title", "Collapse sidebar");
    expect(button).toHaveAttribute("type", "button");
  });

  it("keeps an explicit title", () => {
    render(<IconButton aria-label="Refresh" title="Refresh the list">x</IconButton>);
    expect(screen.getByRole("button", { name: "Refresh" })).toHaveAttribute("title", "Refresh the list");
  });
});

describe("Badge", () => {
  it("renders its text with the tone's colours", () => {
    render(<Badge tone="success">Ready</Badge>);
    expect(screen.getByText("Ready")).toHaveClass("bg-success-soft", "text-success");
  });
});

describe("RelevanceMeter", () => {
  it.each([
    [0.92, 5],
    [0.81, 4],
    [0.64, 3],
    [0.5, 3],
    [0.05, 1],
    [0, 0],
    [-0.2, 0],
    [1.4, 5],
  ])("score %s lights %s of 5 segments", (score, lit) => {
    expect(relevanceSegments(score)).toBe(lit);
  });

  it("is hidden from assistive tech, since the percentage says the same", () => {
    render(<RelevanceMeter score={0.81} />);
    const meter = screen.getByTestId("relevance-meter");
    expect(meter).toHaveAttribute("aria-hidden", "true");
    expect(meter).toHaveAttribute("data-lit", "4");
    expect(meter.querySelectorAll(".bg-accent")).toHaveLength(4);
  });
});

describe("class recipes", () => {
  it("joins only truthy parts", () => {
    expect(cx("a", false, null, undefined, "b")).toBe("a b");
  });

  it("use semantic tokens only, never raw palette colours", () => {
    const recipes = [
      buttonClass("primary"),
      buttonClass("secondary", "sm"),
      buttonClass("ghost"),
      buttonClass("danger"),
      iconButtonClass(),
      iconButtonClass("sm"),
      badgeClass("neutral"),
      badgeClass("accent"),
      badgeClass("warning"),
      badgeClass("danger"),
      cardClass(),
      cardClass(true),
      inputClass(),
      dialogPanelClass(),
      skeletonClass(),
    ];
    for (const recipe of recipes) {
      expect(recipe).not.toMatch(/\b(?:bg|text|border)-(?:neutral|white|black|red|emerald|amber|sky)\b/);
    }
  });

  it("make interactive cards hoverable and static ones not", () => {
    expect(cardClass(true)).toContain("hover:bg-surface-hover");
    expect(cardClass(false)).not.toContain("hover:");
  });
});
