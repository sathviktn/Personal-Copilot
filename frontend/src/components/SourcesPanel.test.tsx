/**
 * Tests for the Sources dashboard.
 *
 * `SourcesPanel` is presentational — all data and side effects arrive via
 * props — so these tests render it with fixture sources and assert on the
 * callbacks it raises: adding a local or Google Drive source, refreshing,
 * disconnecting, closing, plus the loading / empty / error / per-status
 * rendering branches.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SourceSummary } from "../api/client";
import { SourcesPanel } from "./SourcesPanel";
import type { SourcesPanelProps } from "./SourcesPanel";

function source(overrides: Partial<SourceSummary> = {}): SourceSummary {
  return {
    id: "source-1",
    type: "local",
    label: "My Notes",
    detail: "/Users/sat/notes",
    status: "idle",
    progress: 0,
    documents: 0,
    chunks: 0,
    error: null,
    last_synced_at: null,
    created_at: "2026-07-20T00:00:00Z",
    ...overrides,
  };
}

/** Render with no-op defaults; each test overrides only what it inspects. */
function renderPanel(overrides: Partial<SourcesPanelProps> = {}) {
  const props: SourcesPanelProps = {
    sources: [],
    loading: false,
    error: null,
    googleDriveEnabled: false,
    theme: "light",
    onAdd: vi.fn().mockResolvedValue(undefined),
    onSync: vi.fn(),
    onDelete: vi.fn(),
    onClose: vi.fn(),
    ...overrides,
  };
  render(<SourcesPanel {...props} />);
  return props;
}

describe("SourcesPanel", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows a loading message only while the first load is empty", () => {
    renderPanel({ loading: true });
    expect(screen.getByText("Loading sources…")).toBeVisible();
    expect(screen.queryByText("No sources connected yet.")).not.toBeInTheDocument();
  });

  it("shows the empty state once loading finishes with no sources", () => {
    renderPanel();
    expect(screen.getByText("No sources connected yet.")).toBeVisible();
  });

  it("surfaces a hook error", () => {
    renderPanel({ error: "Could not load sources" });
    expect(screen.getByText("Could not load sources")).toBeVisible();
  });

  it("renders each status branch with its details", () => {
    renderPanel({
      sources: [
        source({ id: "a", label: "Syncing", status: "syncing", progress: 40 }),
        source({ id: "b", label: "Done", status: "done", documents: 1, chunks: 7 }),
        source({ id: "c", label: "Many", status: "done", documents: 3, chunks: 9 }),
        source({ id: "d", label: "Broken", status: "error", error: "Folder missing" }),
      ],
    });

    expect(screen.getByText("syncing… 40%")).toBeVisible();
    // Singular / plural file count on finished sources.
    expect(screen.getByText(/^1 file · 7 chunks$/)).toBeVisible();
    expect(screen.getByText(/^3 files · 9 chunks$/)).toBeVisible();
    expect(screen.getByText("Folder missing")).toBeVisible();
    // A source mid-sync can't be refreshed again.
    expect(screen.getByRole("button", { name: "Refresh Syncing" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Refresh Done" })).toBeEnabled();
  });

  it("raises refresh, disconnect, and close callbacks", async () => {
    const props = renderPanel({ sources: [source()] });

    await userEvent.click(screen.getByRole("button", { name: "Refresh My Notes" }));
    await userEvent.click(screen.getByRole("button", { name: "Disconnect My Notes" }));
    await userEvent.click(screen.getByRole("button", { name: "Close sources" }));

    expect(props.onSync).toHaveBeenCalledWith("source-1");
    expect(props.onDelete).toHaveBeenCalledWith("source-1");
    expect(props.onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps Add disabled until a name is typed", async () => {
    renderPanel();
    const add = screen.getByRole("button", { name: "Add source" });
    expect(add).toBeDisabled();

    await userEvent.type(screen.getByPlaceholderText("Name (e.g. Work notes)"), "   ");
    // Whitespace-only names are not valid.
    expect(add).toBeDisabled();
  });

  it("adds a trimmed local folder source and clears the form", async () => {
    const props = renderPanel();

    await userEvent.type(screen.getByPlaceholderText("Name (e.g. Work notes)"), "  Work  ");
    await userEvent.type(screen.getByPlaceholderText("Absolute folder path"), " /docs/work ");
    await userEvent.click(screen.getByRole("button", { name: "Add source" }));

    expect(props.onAdd).toHaveBeenCalledWith("Work", {
      type: "local",
      folder_path: "/docs/work",
    });
    await waitFor(() =>
      expect(screen.getByPlaceholderText("Name (e.g. Work notes)")).toHaveValue(""),
    );
    expect(screen.getByPlaceholderText("Absolute folder path")).toHaveValue("");
  });

  it("hides the source-type picker when Google Drive is disabled", () => {
    renderPanel();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("adds a Google Drive source, defaulting a blank folder id to 'root'", async () => {
    const props = renderPanel({ googleDriveEnabled: true, theme: "dark" });

    await userEvent.selectOptions(screen.getByRole("combobox"), "google_drive");
    await userEvent.type(screen.getByPlaceholderText("Name (e.g. Work notes)"), "Drive");
    await userEvent.clear(screen.getByPlaceholderText("Drive folder id (or 'root')"));
    await userEvent.click(screen.getByRole("button", { name: "Add source" }));

    expect(props.onAdd).toHaveBeenCalledWith("Drive", {
      type: "google_drive",
      folder_id: "root",
    });
  });

  it("disables Add while a submission is in flight", async () => {
    // `useSources.addSource` catches its own errors, so `onAdd` always
    // resolves; a deferred promise lets us observe the in-flight state.
    let resolve: () => void = () => {};
    const onAdd = vi.fn(
      () =>
        new Promise<void>((r) => {
          resolve = r;
        }),
    );
    renderPanel({ onAdd });

    await userEvent.type(screen.getByPlaceholderText("Name (e.g. Work notes)"), "Work");
    const add = screen.getByRole("button", { name: "Add source" });
    await userEvent.click(add);
    expect(add).toBeDisabled();

    resolve();
    await waitFor(() =>
      expect(screen.getByPlaceholderText("Name (e.g. Work notes)")).toHaveValue(""),
    );
    expect(onAdd).toHaveBeenCalledTimes(1);
  });
});
