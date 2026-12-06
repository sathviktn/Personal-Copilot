/**
 * Tests for the status strip (`StatusBar.tsx`) and its wording
 * (`statusDisplay.ts`): service state, model names and index size come from
 * the health probe and knowledge summary the app already has, unknown values
 * are left out rather than guessed, and the strip is not a live region.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { HealthResponse, KnowledgeSummary } from "../api/client";
import { statusStrip } from "../statusDisplay";
import { StatusBar } from "./StatusBar";

afterEach(cleanup);

const HEALTHY: HealthResponse = {
  status: "ok",
  version: "0.8.0",
  ollama: true,
  db: true,
  models: [
    { role: "embedding", name: "nomic-embed-text", present: true },
    { role: "chat", name: "qwen3:14b", present: true },
  ],
};

const SUMMARY: KnowledgeSummary = {
  files: 2,
  passages: 1039,
  wiki: { state: "up_to_date", pages: 1, compiled_at: null },
};

describe("statusStrip", () => {
  it("words a healthy local setup with models and index size", () => {
    expect(statusStrip(HEALTHY, SUMMARY)).toEqual({
      state: "ok",
      label: "Local",
      chatModel: "qwen3:14b",
      embeddingModel: "nomic-embed-text",
      index: "2 files, 1,039 passages",
    });
  });

  it("says checking before the first probe and leaves unknowns out", () => {
    expect(statusStrip(null, null)).toEqual({
      state: "checking",
      label: "Checking",
      chatModel: null,
      embeddingModel: null,
      index: null,
    });
  });

  it("calls an empty index empty and uses singular nouns", () => {
    expect(statusStrip(HEALTHY, { ...SUMMARY, files: 0, passages: 0 }).index).toBe("empty");
    expect(statusStrip(HEALTHY, { ...SUMMARY, files: 1, passages: 1 }).index).toBe("1 file, 1 passage");
  });

  it("reports degraded and down like the sidebar's health dot", () => {
    expect(statusStrip({ ...HEALTHY, ollama: false }, null).label).toBe("Local, degraded");
    expect(statusStrip({ ...HEALTHY, degraded: true }, null).state).toBe("degraded");
    expect(statusStrip({ ...HEALTHY, ollama: false, db: false }, null).label).toBe("Services down");
  });

  it("tolerates an older backend without model status", () => {
    const { models: _models, ...older } = HEALTHY;
    void _models;
    expect(statusStrip(older, SUMMARY).chatModel).toBeNull();
  });
});

describe("StatusBar", () => {
  it("renders a labelled footer with the state, models and index", () => {
    render(<StatusBar health={HEALTHY} summary={SUMMARY} />);
    const footer = screen.getByRole("contentinfo", { name: "Status" });
    expect(footer).toHaveTextContent("Local");
    expect(footer).toHaveTextContent("Model qwen3:14b");
    expect(footer).toHaveTextContent("Embeddings nomic-embed-text");
    expect(footer).toHaveTextContent("Index 2 files, 1,039 passages");
    expect(footer).toHaveTextContent("Runs on this machine");
  });

  it("is not a live region (the health dot already announces changes)", () => {
    render(<StatusBar health={HEALTHY} summary={SUMMARY} />);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByRole("contentinfo")).not.toHaveAttribute("aria-live");
  });

  it("omits items it does not know yet", () => {
    render(<StatusBar health={null} summary={null} />);
    const footer = screen.getByRole("contentinfo");
    expect(footer).toHaveTextContent("Checking");
    expect(footer).not.toHaveTextContent("Model");
    expect(footer).not.toHaveTextContent("Index");
  });
});
