/**
 * Tests for the Indexed files view's pure helpers (#183).
 *
 * These pin the wording a user reads: the one-line summary (plurals and
 * the three wiki states), where a passage sits in its file (page for a
 * PDF, slide for a deck, neither for text), and the indexed-time format.
 */
import { describe, expect, it } from "vitest";

import type { KnowledgeSummary } from "./api/client";
import { formatIndexedAt, knowledgeSummaryLine, passageLabel } from "./knowledgeDisplay";

function summary(overrides: Partial<KnowledgeSummary> = {}): KnowledgeSummary {
  return {
    files: 8,
    passages: 46,
    wiki: { state: "up_to_date", pages: 8, compiled_at: "2026-12-04T01:00:00Z" },
    ...overrides,
  };
}

describe("knowledgeSummaryLine", () => {
  it("says files, passages and wiki state in one line", () => {
    expect(knowledgeSummaryLine(summary())).toBe("8 files, 46 passages, wiki up to date");
  });

  it("uses the singular for one file and one passage", () => {
    expect(knowledgeSummaryLine(summary({ files: 1, passages: 1 }))).toBe(
      "1 file, 1 passage, wiki up to date",
    );
  });

  it("names a stale and a never-compiled wiki", () => {
    const stale = summary({ wiki: { state: "stale", pages: 2, compiled_at: null } });
    const never = summary({ wiki: { state: "not_compiled", pages: 0, compiled_at: null } });

    expect(knowledgeSummaryLine(stale)).toBe("8 files, 46 passages, wiki out of date");
    expect(knowledgeSummaryLine(never)).toBe("8 files, 46 passages, wiki not compiled");
  });

  it("says nothing is indexed for an empty knowledge base", () => {
    const empty = summary({
      files: 0,
      passages: 0,
      wiki: { state: "not_compiled", pages: 0, compiled_at: null },
    });

    expect(knowledgeSummaryLine(empty)).toBe("Nothing indexed yet");
  });
});

describe("passageLabel", () => {
  const passage = { page_number: 3, chunk_index: 0, text: "x" };

  it("names the page of a PDF passage and its position", () => {
    expect(passageLabel("reports/Q3.PDF", passage, 4, 46)).toBe("Passage 5 of 46 · page 3");
  });

  it("names the slide of a deck passage", () => {
    expect(passageLabel("talks/intro.pptx", passage, 0, 2)).toBe("Passage 1 of 2 · slide 3");
  });

  it("leaves the page out for files without pages", () => {
    expect(passageLabel("notes/a.md", { ...passage, page_number: 1 }, 1, 2)).toBe(
      "Passage 2 of 2",
    );
  });
});

describe("formatIndexedAt", () => {
  it("formats an ISO time as a readable local date and time", () => {
    expect(formatIndexedAt("2026-12-04T01:05:00Z", "en-AU", "Australia/Melbourne")).toBe(
      "4 Dec 2026, 12:05 pm",
    );
  });

  it("returns the input unchanged when it is not a date", () => {
    expect(formatIndexedAt("not a date")).toBe("not a date");
  });
});
