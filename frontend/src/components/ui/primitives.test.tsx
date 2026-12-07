/**
 * Tests for the shared UI primitives (`ui/Badge.tsx`, `ui/styles.ts`):
 * token-only class recipes, and the relevance meter's score-to-segments mapping.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { Badge, RelevanceMeter } from "./Badge";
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
