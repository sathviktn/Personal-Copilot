/**
 * Tests for the Indexed files hook (#183).
 *
 * Covers: one load on mount and no polling (the shell calls `refresh` when
 * an ingest, sync or compile finishes), the error state, opening a file and
 * paging through its passages, and the two refresh rules — a file that is
 * no longer indexed closes, an open file reloads from its first page. Also
 * that a slow answer for a file the user already left is dropped.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, knowledgeApi } from "../api/client";
import type {
  KnowledgeFile,
  KnowledgePassagesResponse,
  KnowledgeSummary,
} from "../api/client";
import { PASSAGES_PAGE_SIZE, useKnowledge } from "./useKnowledge";

const SUMMARY: KnowledgeSummary = {
  files: 2,
  passages: 25,
  wiki: { state: "up_to_date", pages: 1, compiled_at: "2026-12-04T01:00:00Z" },
};

function file(file_path: string, passages = 1): KnowledgeFile {
  return {
    file_path,
    passages,
    indexed_at: "2026-12-04T01:00:00Z",
    has_wiki_page: false,
  };
}

/** A passages page with `count` passages starting at `offset`. */
function page(
  file_path: string,
  offset: number,
  count: number,
  total: number,
): KnowledgePassagesResponse {
  return {
    file_path,
    total,
    offset,
    limit: PASSAGES_PAGE_SIZE,
    passages: Array.from({ length: count }, (_, i) => ({
      page_number: 1,
      chunk_index: offset + i,
      text: `${file_path} passage ${offset + i}`,
    })),
  };
}

describe("useKnowledge", () => {
  beforeEach(() => {
    vi.spyOn(knowledgeApi, "summary").mockResolvedValue(SUMMARY);
    vi.spyOn(knowledgeApi, "listFiles").mockResolvedValue({
      files: [file("long.md", 25), file("short.md")],
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads the summary and file list once on mount, without polling", async () => {
    const { result } = renderHook(() => useKnowledge());

    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.summary).toEqual(SUMMARY);
    expect(result.current.files.map((f) => f.file_path)).toEqual(["long.md", "short.md"]);
    expect(result.current.error).toBeNull();

    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(knowledgeApi.listFiles).toHaveBeenCalledTimes(1);
  });

  it("reports an error when the knowledge base cannot be read", async () => {
    vi.spyOn(knowledgeApi, "summary").mockRejectedValue(new Error("offline"));

    const { result } = renderHook(() => useKnowledge());

    await waitFor(() => expect(result.current.error).toBe("Could not load indexed files"));
    expect(result.current.loading).toBe(false);
  });

  it("opens a file and pages through its passages", async () => {
    const passages = vi
      .spyOn(knowledgeApi, "passages")
      .mockResolvedValueOnce(page("long.md", 0, PASSAGES_PAGE_SIZE, 25))
      .mockResolvedValueOnce(page("long.md", PASSAGES_PAGE_SIZE, 5, 25));
    const { result } = renderHook(() => useKnowledge());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(() => result.current.openFile("long.md"));

    expect(result.current.selected).toBe("long.md");
    expect(result.current.passages).toHaveLength(PASSAGES_PAGE_SIZE);
    expect(result.current.passagesTotal).toBe(25);
    expect(result.current.hasMore).toBe(true);

    await act(() => result.current.loadMore());

    expect(passages).toHaveBeenLastCalledWith("long.md", PASSAGES_PAGE_SIZE, PASSAGES_PAGE_SIZE);
    expect(result.current.passages).toHaveLength(25);
    expect(result.current.passages[24].text).toBe("long.md passage 24");
    expect(result.current.hasMore).toBe(false);
  });

  it("shows a passages error without losing the file list", async () => {
    vi.spyOn(knowledgeApi, "passages").mockRejectedValue(
      new ApiError("File is not indexed", 404, { detail: "File is not indexed" }),
    );
    const { result } = renderHook(() => useKnowledge());
    await waitFor(() => expect(result.current.loading).toBe(false));

    await act(() => result.current.openFile("short.md"));

    expect(result.current.passagesError).toBe("File is not indexed");
    expect(result.current.files).toHaveLength(2);
  });

  it("closes the open file when a refresh shows it is no longer indexed", async () => {
    vi.spyOn(knowledgeApi, "passages").mockResolvedValue(page("short.md", 0, 1, 1));
    const { result } = renderHook(() => useKnowledge());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(() => result.current.openFile("short.md"));

    vi.spyOn(knowledgeApi, "listFiles").mockResolvedValue({ files: [file("long.md", 25)] });
    await act(() => result.current.refresh());

    expect(result.current.selected).toBeNull();
    expect(result.current.passages).toEqual([]);
    expect(result.current.files.map((f) => f.file_path)).toEqual(["long.md"]);
  });

  it("reloads an open file from its first page on refresh", async () => {
    const passages = vi
      .spyOn(knowledgeApi, "passages")
      .mockResolvedValueOnce(page("long.md", 0, PASSAGES_PAGE_SIZE, 25))
      .mockResolvedValueOnce(page("long.md", PASSAGES_PAGE_SIZE, 5, 25))
      .mockResolvedValueOnce(page("long.md", 0, 3, 3));
    const { result } = renderHook(() => useKnowledge());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(() => result.current.openFile("long.md"));
    await act(() => result.current.loadMore());

    await act(() => result.current.refresh());

    expect(passages).toHaveBeenLastCalledWith("long.md", 0, PASSAGES_PAGE_SIZE);
    expect(result.current.selected).toBe("long.md");
    expect(result.current.passages).toHaveLength(3);
    expect(result.current.passagesTotal).toBe(3);
  });

  it("drops a slow answer for a file the user already left", async () => {
    let resolveSlow: (value: KnowledgePassagesResponse) => void = () => undefined;
    vi.spyOn(knowledgeApi, "passages")
      .mockImplementationOnce(
        () => new Promise((resolve) => {
          resolveSlow = resolve;
        }),
      )
      .mockResolvedValueOnce(page("short.md", 0, 1, 1));
    const { result } = renderHook(() => useKnowledge());
    await waitFor(() => expect(result.current.loading).toBe(false));

    let slow: Promise<void> = Promise.resolve();
    act(() => {
      slow = result.current.openFile("long.md");
    });
    await act(() => result.current.openFile("short.md"));
    await act(async () => {
      resolveSlow(page("long.md", 0, PASSAGES_PAGE_SIZE, 25));
      await slow;
    });

    expect(result.current.selected).toBe("short.md");
    expect(result.current.passages.map((p) => p.text)).toEqual(["short.md passage 0"]);
  });

  it("goes back to the list when the file is closed", async () => {
    vi.spyOn(knowledgeApi, "passages").mockResolvedValue(page("short.md", 0, 1, 1));
    const { result } = renderHook(() => useKnowledge());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(() => result.current.openFile("short.md"));

    act(() => result.current.closeFile());

    expect(result.current.selected).toBeNull();
    expect(result.current.passages).toEqual([]);
  });
});
