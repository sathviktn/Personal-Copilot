/**
 * Tests for the Settings page (#160).
 *
 * Pins three things a first-time user saw wrong: chunk settings are in
 * characters (not tokens) and default to the backend's own values read from
 * `GET /ingest/defaults`; an untouched or blank field stays `null` so the
 * server default applies; and Theme lives under its own Appearance heading.
 * The Gmail card is stubbed: it is covered by GmailCard.test.tsx.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { UseGmailResult } from "../hooks/useGmail";
import type { AppSettings } from "./SettingsPage";
import { SettingsPage } from "./SettingsPage";

vi.mock("./GmailCard", () => ({ GmailCard: () => null }));

/** The shell's one Gmail instance, as it looks while Gmail is off. */
const GMAIL_OFF: UseGmailResult = {
  status: null,
  disabled: true,
  error: null,
  busy: null,
  connect: vi.fn(),
  syncNow: vi.fn(),
  disconnect: vi.fn(),
};

const unset: AppSettings = { chunkSize: null, chunkOverlap: null, theme: "light" };

function renderPage(settings: AppSettings = unset) {
  const onSave = vi.fn();
  render(
    <SettingsPage settings={settings} onSave={onSave} onClose={vi.fn()} gmail={GMAIL_OFF} />,
  );
  return { onSave };
}

describe("SettingsPage", () => {
  beforeEach(() => {
    vi.spyOn(api, "ingestDefaults").mockResolvedValue({ chunk_size: 400, chunk_overlap: 50 });
  });

  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("puts Theme under its own Appearance heading, not Ingestion", () => {
    renderPage();

    const appearance = screen.getByRole("region", { name: "Appearance" });
    const ingestion = screen.getByRole("region", { name: "Ingestion" });
    expect(within(appearance).getByText("Theme")).toBeVisible();
    expect(within(ingestion).queryByText("Theme")).not.toBeInTheDocument();
  });

  it("describes chunk settings in characters, never tokens", () => {
    renderPage();

    const ingestion = screen.getByRole("region", { name: "Ingestion" });
    expect(within(ingestion).getAllByText(/characters/i).length).toBeGreaterThan(0);
    expect(within(ingestion).queryByText(/token/i)).not.toBeInTheDocument();
  });

  it("states exactly which ingests the chunk settings apply to", () => {
    renderPage();

    expect(screen.getByText(/files you add in a chat/i)).toBeVisible();
    expect(screen.getByText(/folders added under Sources/i)).toBeVisible();
  });

  it("shows the backend defaults when nothing is overridden", async () => {
    renderPage();

    const size = screen.getByLabelText("Chunk size (characters)");
    const overlap = screen.getByLabelText("Chunk overlap (characters)");
    expect(size).toHaveValue(null);
    expect(await screen.findByPlaceholderText("400 (default)")).toBe(size);
    expect(overlap).toHaveAttribute("placeholder", "50 (default)");
  });

  it("keeps untouched chunk fields unset when only the theme changes", async () => {
    const { onSave } = renderPage();
    await screen.findByPlaceholderText("400 (default)");

    fireEvent.click(screen.getByRole("button", { name: /Dark/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(onSave).toHaveBeenCalledWith({ chunkSize: null, chunkOverlap: null, theme: "dark" });
  });

  it("saves a customised chunk size as an override", async () => {
    const { onSave } = renderPage();
    await screen.findByPlaceholderText("400 (default)");

    fireEvent.change(screen.getByLabelText("Chunk size (characters)"), {
      target: { value: "600" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(onSave).toHaveBeenCalledWith({ chunkSize: 600, chunkOverlap: null, theme: "light" });
  });

  it("stores a value equal to the server default as unset", async () => {
    const { onSave } = renderPage({ ...unset, chunkSize: 600 });
    await screen.findByPlaceholderText("400 (default)");

    fireEvent.change(screen.getByLabelText("Chunk size (characters)"), {
      target: { value: "400" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(onSave).toHaveBeenCalledWith({ chunkSize: null, chunkOverlap: null, theme: "light" });
  });

  it("clearing an override returns it to the server default", async () => {
    const { onSave } = renderPage({ ...unset, chunkOverlap: 80 });
    await screen.findByPlaceholderText("400 (default)");

    fireEvent.change(screen.getByLabelText("Chunk overlap (characters)"), {
      target: { value: "" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(onSave).toHaveBeenCalledWith({ chunkSize: null, chunkOverlap: null, theme: "light" });
  });

  it("clamps overlap below the effective chunk size", async () => {
    const { onSave } = renderPage();
    await screen.findByPlaceholderText("400 (default)");

    fireEvent.change(screen.getByLabelText("Chunk overlap (characters)"), {
      target: { value: "900" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(onSave).toHaveBeenCalledWith({ chunkSize: null, chunkOverlap: 390, theme: "light" });
  });

  it("leaves no 'Saved' timer running after it closes (#256)", async () => {
    vi.useFakeTimers();
    renderPage();
    await vi.advanceTimersByTimeAsync(0);

    fireEvent.click(screen.getByRole("button", { name: /Dark/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByText(/Saved/)).toBeInTheDocument();
    cleanup();

    expect(vi.getTimerCount()).toBe(0);
    vi.useRealTimers();
  });

  it("still renders when the defaults request fails", async () => {
    vi.spyOn(api, "ingestDefaults").mockRejectedValue(new Error("offline"));
    renderPage();

    expect(await screen.findAllByPlaceholderText("Server default")).toHaveLength(2);
  });
});
