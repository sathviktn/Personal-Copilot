/**
 * Tests for `FirstRunGuide` (#207): the three steps from an empty app to
 * the first cited answer, in each state the shell can hand it.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { HealthResponse, IngestStatus, KnowledgeFile } from "../api/client";
import { FirstRunGuide } from "./FirstRunGuide";
import type { FirstRunGuideProps } from "./FirstRunGuide";

const READY: HealthResponse = {
  status: "ok",
  version: "0.7.0",
  ollama: true,
  ollama_version: "0.23.2",
  db: true,
  models: [
    { role: "embedding", name: "nomic-embed-text", present: true },
    { role: "chat", name: "qwen3:14b", present: true },
  ],
};

const RUNNING: IngestStatus = {
  state: "running",
  progress: 40,
  folder_label: "notes",
  documents: 5,
  documents_done: 2,
  chunks: 0,
  files: [],
  error: null,
};

const FILES: KnowledgeFile[] = [
  { file_path: "notes/kubernetes.md", passages: 3, indexed_at: "", has_wiki_page: false },
];

function renderGuide(overrides: Partial<FirstRunGuideProps> = {}) {
  const props: FirstRunGuideProps = {
    health: READY,
    indexedFiles: 0,
    files: [],
    ingest: null,
    onChooseFolder: vi.fn(),
    onChooseFiles: vi.fn(),
    onAddFolderPath: vi.fn(),
    onUsePrompt: vi.fn(),
    onDismiss: vi.fn(),
    ...overrides,
  };
  render(<FirstRunGuide {...props} />);
  return props;
}

/** The `<li>` of step `n` (1-based) in the guide's ordered list. */
function step(n: number) {
  return within(screen.getByRole("list", { name: "Setup steps" })).getAllByRole("listitem", {
    name: /^Step/,
  })[n - 1];
}

describe("FirstRunGuide", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("says plainly that nothing leaves the machine", () => {
    renderGuide();
    expect(screen.getByRole("region", { name: "Get started" })).toBeVisible();
    expect(screen.getByText(/Nothing leaves this machine/)).toBeVisible();
  });

  it("not ready: lists what is down with the command that fixes it", () => {
    renderGuide({
      health: {
        ...READY,
        db: false,
        models: [
          { role: "embedding", name: "nomic-embed-text", present: true },
          { role: "chat", name: "qwen3:14b", present: false },
        ],
      },
    });
    const readiness = step(1);
    expect(within(readiness).getByText("Not ready yet")).toBeVisible();
    expect(within(readiness).getByText("make dev-postgres")).toBeVisible();
    expect(within(readiness).getByText("ollama pull qwen3:14b")).toBeVisible();
    expect(within(readiness).getByText(/checks again every 30 seconds/)).toBeVisible();
  });

  it("checking: shows a neutral state before the first health answer", () => {
    renderGuide({ health: null });
    expect(within(step(1)).getByText("Checking…")).toBeVisible();
  });

  it("ready and empty: offers the existing upload flow and waits on step 3", async () => {
    const props = renderGuide();
    expect(within(step(1)).getByText("Ready")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Choose a folder" }));
    await userEvent.click(screen.getByRole("button", { name: "Choose files" }));
    await userEvent.click(screen.getByRole("button", { name: "Add a folder by path" }));
    expect(props.onChooseFolder).toHaveBeenCalledTimes(1);
    expect(props.onChooseFiles).toHaveBeenCalledTimes(1);
    expect(props.onAddFolderPath).toHaveBeenCalledTimes(1);
    // No example prompts until something is indexed.
    expect(within(step(3)).queryAllByRole("button")).toHaveLength(0);
    expect(within(step(3)).getByText(/after your documents are indexed/)).toBeVisible();
  });

  it("indexing: shows progress and holds the pickers", () => {
    renderGuide({ ingest: RUNNING });
    const add = step(2);
    expect(within(add).getByText("Indexing notes: 2 of 5 files")).toBeVisible();
    expect(within(add).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "40");
    expect(screen.getByRole("button", { name: "Choose a folder" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Choose files" })).toBeDisabled();
  });

  it("indexing failed: shows the job's error", () => {
    renderGuide({ ingest: { ...RUNNING, state: "error", error: "Ollama is down" } });
    expect(within(step(2)).getByRole("alert")).toHaveTextContent(
      "Indexing stopped: Ollama is down",
    );
  });

  it("indexed: step 2 is done and example prompts fill the composer", async () => {
    const props = renderGuide({ indexedFiles: 1, files: FILES });
    expect(within(step(2)).getByText("1 document indexed")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Choose a folder" })).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Summarise the key points of kubernetes.md" }),
    );
    expect(props.onUsePrompt).toHaveBeenCalledWith("Summarise the key points of kubernetes.md");
  });

  it("can be dismissed before anything is indexed", async () => {
    const props = renderGuide();
    await userEvent.click(screen.getByRole("button", { name: "Skip guide" }));
    expect(props.onDismiss).toHaveBeenCalledTimes(1);
  });

  it("takes its colours from the theme tokens (one class for both themes)", () => {
    renderGuide();
    expect(screen.getByRole("region", { name: "Get started" }).className).toContain(
      "bg-surface",
    );
  });
});
