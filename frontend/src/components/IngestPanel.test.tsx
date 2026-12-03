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
});
