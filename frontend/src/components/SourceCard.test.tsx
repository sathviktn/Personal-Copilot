/**
 * Tests for the citation card (#157).
 *
 * Since #157 one card stands for one *file*: the backend groups the
 * retrieved passages per file and reports how many there were, so the
 * card shows that count next to the best passage's score.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { SourceCard } from "./SourceCard";

afterEach(cleanup);

describe("SourceCard", () => {
  it("shows the file name, full path and best score", () => {
    render(
      <SourceCard
        source={{ file_path: "projects/atlas-migration.md", score: 0.64 }}
      />,
    );

    expect(screen.getByText("atlas-migration.md")).toBeInTheDocument();
    expect(screen.getByText("projects/atlas-migration.md")).toBeInTheDocument();
    expect(screen.getByText("64% match")).toBeInTheDocument();
  });

  it("shows how many passages the file contributed when more than one", () => {
    render(
      <SourceCard
        source={{
          file_path: "projects/atlas-migration.md",
          score: 0.64,
          passages: 3,
        }}
      />,
    );

    expect(screen.getByText("3 passages")).toBeInTheDocument();
  });

  it("omits the passage count for a single passage or an older source", () => {
    const { rerender } = render(
      <SourceCard source={{ file_path: "a.md", score: 0.6, passages: 1 }} />,
    );
    expect(screen.queryByText(/passage/)).not.toBeInTheDocument();

    rerender(<SourceCard source={{ file_path: "a.md", score: 0.6 }} />);
    expect(screen.queryByText(/passage/)).not.toBeInTheDocument();
  });
});
