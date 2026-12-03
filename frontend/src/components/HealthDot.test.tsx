/**
 * Tests for `HealthDot`, including the #32 degraded states.
 *
 * Colour is asserted through a `data-state` attribute (not Tailwind classes)
 * and the summary through the accessible label, so restyles don't break them.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { HealthResponse } from "../api/client";
import { HealthDot } from "./HealthDot";

const healthy: HealthResponse = {
  status: "ok",
  version: "0.6.0",
  ollama: true,
  db: true,
  hybrid_search: "ok",
  hybrid_search_error: null,
  last_background_error: null,
  degraded: false,
};

function dot() {
  return screen.getByRole("status");
}

afterEach(cleanup);

describe("HealthDot", () => {
  it("is neutral while the first probe is in flight", () => {
    render(<HealthDot health={null} />);
    expect(dot()).toHaveAttribute("data-state", "checking");
    expect(dot()).toHaveAccessibleName("Checking");
  });

  it("is ok when dependencies are up and nothing is degraded", () => {
    render(<HealthDot health={healthy} />);
    expect(dot()).toHaveAttribute("data-state", "ok");
    expect(dot()).toHaveAccessibleName("Ollama ok DB ok");
  });

  it("goes amber and explains a degraded full-text leg", () => {
    render(
      <HealthDot
        health={{
          ...healthy,
          hybrid_search: "degraded",
          hybrid_search_error: "ProgrammingError: bad tsquery",
          degraded: true,
        }}
      />,
    );
    expect(dot()).toHaveAttribute("data-state", "degraded");
    expect(dot().getAttribute("aria-label")).toContain(
      "Hybrid search degraded (vector-only): ProgrammingError: bad tsquery",
    );
  });

  it("goes amber and shows the last background error", () => {
    render(
      <HealthDot
        health={{
          ...healthy,
          last_background_error: {
            source: "app.api.ingest",
            message: "ingest failed for notes: RuntimeError: boom",
            at: "2026-12-03T05:00:00+00:00",
          },
          degraded: true,
        }}
      />,
    );
    expect(dot()).toHaveAttribute("data-state", "degraded");
    expect(dot().getAttribute("aria-label")).toContain(
      "Last background error (app.api.ingest): ingest failed for notes: RuntimeError: boom",
    );
  });

  it("stays green for an old error but still mentions it", () => {
    render(
      <HealthDot
        health={{
          ...healthy,
          last_background_error: {
            source: "app.api.wiki",
            message: "wiki compile failed",
            at: "2026-12-01T00:00:00+00:00",
          },
          degraded: false,
        }}
      />,
    );
    expect(dot()).toHaveAttribute("data-state", "ok");
    expect(dot().getAttribute("aria-label")).toContain("wiki compile failed");
  });

  it("is amber when exactly one dependency is down", () => {
    render(<HealthDot health={{ ...healthy, db: false }} />);
    expect(dot()).toHaveAttribute("data-state", "degraded");
  });

  it("is red when both dependencies are down, even if degraded", () => {
    render(
      <HealthDot health={{ ...healthy, ollama: false, db: false, degraded: true }} />,
    );
    expect(dot()).toHaveAttribute("data-state", "down");
  });

  it("tolerates an older backend without the degraded fields", () => {
    render(
      <HealthDot health={{ status: "ok", version: "0.5.0", ollama: true, db: true }} />,
    );
    expect(dot()).toHaveAttribute("data-state", "ok");
  });
});
