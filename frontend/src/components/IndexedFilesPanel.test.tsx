/**
 * Tests for the Indexed files panel (#183).
 *
 * The panel is presentational: it renders whatever `useKnowledge` holds and
 * raises its actions. One test per state a user can meet: loading, error,
 * empty knowledge base, the file list, an open file with "load more", the
 * passages' own loading and error states, and the dark theme.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { UseKnowledgeResult } from "../hooks/useKnowledge";
import { IndexedFilesPanel } from "./IndexedFilesPanel";

/** A hook result with sensible defaults and spy actions. */
function knowledge(overrides: Partial<UseKnowledgeResult> = {}): UseKnowledgeResult {
  return {
    summary: {
      files: 2,
      passages: 26,
      wiki: { state: "up_to_date", pages: 1, compiled_at: "2026-12-04T01:00:00Z" },
    },
    files: [
      {
        file_path: "notes/very/deep/folder/meeting-notes.md",
        passages: 25,
        indexed_at: "2026-12-04T01:00:00Z",
        has_wiki_page: true,
      },
      {
        file_path: "reports/q3.pdf",
        passages: 1,
        indexed_at: "2026-12-03T01:00:00Z",
        has_wiki_page: false,
      },
    ],
    loading: false,
    error: null,
    selected: null,
    passages: [],
    passagesTotal: 0,
    passagesLoading: false,
    passagesError: null,
    hasMore: false,
    refresh: vi.fn().mockResolvedValue(undefined),
    openFile: vi.fn().mockResolvedValue(undefined),
    closeFile: vi.fn(),
    loadMore: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

function renderPanel(state: UseKnowledgeResult, theme: "light" | "dark" = "light") {
  const onClose = vi.fn();
  render(<IndexedFilesPanel knowledge={state} theme={theme} onClose={onClose} />);
  return { onClose };
}

describe("IndexedFilesPanel", () => {
  afterEach(() => {
    cleanup();
  });

  it("shows a loading state before the first answer", () => {
    renderPanel(knowledge({ summary: null, files: [], loading: true }));

    expect(screen.getByRole("status")).toHaveTextContent("Loading indexed files…");
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("shows the error and lets the user retry", async () => {
    const state = knowledge({ summary: null, files: [], error: "Could not load indexed files" });
    renderPanel(state);

    expect(screen.getByRole("alert")).toHaveTextContent("Could not load indexed files");
    await userEvent.click(screen.getByRole("button", { name: "Refresh indexed files" }));
    expect(state.refresh).toHaveBeenCalledTimes(1);
  });

  it("explains how to add documents when nothing is indexed", () => {
    renderPanel(
      knowledge({
        summary: {
          files: 0,
          passages: 0,
          wiki: { state: "not_compiled", pages: 0, compiled_at: null },
        },
        files: [],
      }),
    );

    expect(screen.getByText("Nothing indexed yet")).toBeVisible();
    expect(screen.getByText(/Add a folder in Sources/)).toBeVisible();
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("lists each file with its passages, indexed time and wiki page", async () => {
    const state = knowledge();
    renderPanel(state);

    expect(screen.getByText("2 files, 26 passages, wiki up to date")).toBeVisible();
    const rows = within(screen.getByRole("list", { name: "Indexed files" })).getAllByRole(
      "listitem",
    );
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("notes/very/deep/folder/meeting-notes.md");
    expect(rows[0]).toHaveTextContent("25 passages");
    expect(rows[0]).toHaveTextContent("Wiki page");
    expect(rows[1]).toHaveTextContent("1 passage");
    expect(rows[1]).not.toHaveTextContent("Wiki page");

    await userEvent.click(
      screen.getByRole("button", { name: /reports\/q3\.pdf/ }),
    );
    expect(state.openFile).toHaveBeenCalledWith("reports/q3.pdf");
  });

  it("reads an open file's passages in order and loads more", async () => {
    const state = knowledge({
      selected: "reports/q3.pdf",
      passages: [
        { page_number: 1, chunk_index: 0, text: "First passage text." },
        { page_number: 2, chunk_index: 1, text: "Second passage text." },
      ],
      passagesTotal: 25,
      hasMore: true,
    });
    renderPanel(state);

    expect(screen.getByRole("heading", { name: "reports/q3.pdf" })).toBeVisible();
    const passages = within(screen.getByRole("list", { name: "Passages" })).getAllByRole(
      "listitem",
    );
    expect(passages[0]).toHaveTextContent("Passage 1 of 25 · page 1");
    expect(passages[0]).toHaveTextContent("First passage text.");
    expect(passages[1]).toHaveTextContent("Passage 2 of 25 · page 2");
    expect(screen.getByText("Showing 2 of 25 passages")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Load more passages" }));
    expect(state.loadMore).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "All files" }));
    expect(state.closeFile).toHaveBeenCalledTimes(1);
  });

  it("hides load more once every passage is shown", () => {
    renderPanel(
      knowledge({
        selected: "reports/q3.pdf",
        passages: [{ page_number: 1, chunk_index: 0, text: "Only passage." }],
        passagesTotal: 1,
      }),
    );

    expect(screen.queryByRole("button", { name: "Load more passages" })).not.toBeInTheDocument();
    expect(screen.getByText("Showing 1 of 1 passage")).toBeVisible();
  });

  it("shows the passages' loading and error states", () => {
    renderPanel(knowledge({ selected: "reports/q3.pdf", passagesLoading: true }));
    expect(screen.getByRole("status")).toHaveTextContent("Loading passages…");

    cleanup();
    renderPanel(knowledge({ selected: "reports/q3.pdf", passagesError: "File is not indexed" }));
    expect(screen.getByRole("alert")).toHaveTextContent("File is not indexed");
  });

  it("closes from its header", async () => {
    const { onClose } = renderPanel(knowledge());

    await userEvent.click(screen.getByRole("button", { name: "Close indexed files" }));

    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("uses the dark palette in the dark theme", () => {
    renderPanel(knowledge(), "dark");

    expect(screen.getByTestId("indexed-files-panel")).toHaveClass("bg-neutral-950");
  });
});
