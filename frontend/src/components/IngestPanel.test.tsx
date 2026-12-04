import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { IngestStatus } from "../api/client";
import { IngestPanel } from "./IngestPanel";
import type { IngestPanelHandle } from "./IngestPanel";

const doneStatus: IngestStatus = {
  state: "done",
  progress: 100,
  folder_label: "Selected files",
  documents: 1,
  documents_done: 1,
  chunks: 2,
  files: [
    {
      file_path: "note.md",
      status: "ingested",
      chunks: 2,
      error: null,
    },
  ],
  error: null,
};

describe("IngestPanel", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("reports every status change to onStatusChange (#207)", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(doneStatus);
    const onStatusChange = vi.fn();

    render(<IngestPanel onStatusChange={onStatusChange} />);
    expect(onStatusChange).toHaveBeenLastCalledWith(expect.objectContaining({ state: "idle" }));

    const file = new File(["# Note"], "note.md", { type: "text/markdown" });
    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [file] },
    });

    await waitFor(() =>
      expect(onStatusChange).toHaveBeenCalledWith(
        expect.objectContaining({ state: "running", documents: 1 }),
      ),
    );
    await waitFor(() => expect(onStatusChange).toHaveBeenLastCalledWith(doneStatus), {
      timeout: 3000,
    });
  });

  it("uploads manually selected files through the file picker", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(doneStatus);

    render(<IngestPanel />);

    const fileInput = screen.getByLabelText("Choose files to ingest");
    const first = new File(["# Note"], "note.md", { type: "text/markdown" });
    const second = new File(["hello"], "todo.txt", { type: "text/plain" });
    fireEvent.change(fileInput, { target: { files: [first, second] } });

    await waitFor(() =>
      expect(api.ingestUpload).toHaveBeenCalledWith(
        [first, second],
        "Selected files",
        undefined,
        undefined,
      ),
    );
  });

  it("starts google drive ingestion through the same polling flow", async () => {
    vi.spyOn(api, "ingest").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue({
      ...doneStatus,
      folder_label: "Google Drive: root",
      files: [
        {
          file_path: "notes.md",
          status: "ingested",
          chunks: 2,
          error: null,
        },
      ],
    });
    const ref = createRef<IngestPanelHandle>();

    render(<IngestPanel ref={ref} />);

    await ref.current?.ingestGoogleDrive("root");

    await waitFor(() =>
      expect(api.ingest).toHaveBeenCalledWith({
        source: {
          type: "google_drive",
          folder_id: "root",
        },
      }),
    );
  });

  it("propagates google drive ingestion startup errors to callers", async () => {
    vi.spyOn(api, "ingest").mockRejectedValue(new Error("Drive ingest failed"));
    const ref = createRef<IngestPanelHandle>();

    render(<IngestPanel ref={ref} />);

    await expect(ref.current?.ingestGoogleDrive("root")).rejects.toThrow(
      "Drive ingest failed",
    );
    expect(await screen.findByText("Drive ingest failed")).toBeVisible();
  });

  it("does not send chunk settings the user never overrode", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(doneStatus);

    render(<IngestPanel chunkSize={null} chunkOverlap={null} />);

    const note = new File(["# Note"], "note.md", { type: "text/markdown" });
    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [note] },
    });

    await waitFor(() =>
      expect(api.ingestUpload).toHaveBeenCalledWith([note], "note.md", undefined, undefined),
    );
  });

  it("sends chunk overrides when the user set them", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(doneStatus);

    render(<IngestPanel chunkSize={600} chunkOverlap={null} />);

    const note = new File(["# Note"], "note.md", { type: "text/markdown" });
    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [note] },
    });

    await waitFor(() =>
      expect(api.ingestUpload).toHaveBeenCalledWith([note], "note.md", 600, undefined),
    );
  });

  it("reports a partial upload as added + skipped, not as an error", async () => {
    const partial: IngestStatus = {
      ...doneStatus,
      state: "partial",
      documents: 2,
      documents_done: 3,
      chunks: 4,
      failed: 1,
      files: [
        { file_path: "a.md", status: "ingested", chunks: 2, error: null },
        { file_path: "b.md", status: "ingested", chunks: 2, error: null },
        { file_path: "photo.png", status: "failed", chunks: 0, error: "Unsupported file type" },
      ],
    };
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(partial);
    const onIngestComplete = vi.fn();

    render(<IngestPanel onIngestComplete={onIngestComplete} />);
    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [new File(["x"], "a.md")] },
    });

    expect(
      await screen.findByText("2 files added · 1 skipped · 4 chunks", undefined, { timeout: 3000 }),
    ).toBeVisible();
    expect(screen.getByText("Skipped")).toBeVisible();
    expect(onIngestComplete).toHaveBeenCalledWith(partial);
  });

  it("keeps an all-failed upload as an error", async () => {
    const allFailed: IngestStatus = {
      ...doneStatus,
      state: "error",
      documents: 0,
      chunks: 0,
      failed: 1,
      files: [{ file_path: "photo.png", status: "failed", chunks: 0, error: "Unsupported file type" }],
      error: "None of the 1 file(s) could be added",
    };
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(allFailed);

    render(<IngestPanel />);
    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [new File(["x"], "photo.png")] },
    });

    expect(
      await screen.findByText("None of the 1 file(s) could be added", undefined, { timeout: 3000 }),
    ).toBeVisible();
  });
});
