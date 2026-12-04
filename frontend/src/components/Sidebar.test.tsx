/**
 * Tests for the left-rail `Sidebar`.
 *
 * The sidebar is presentational, but it mounts `KnowledgeBaseControls`, which polls
 * the wiki/watcher status endpoints — those are stubbed so no network is
 * touched. Assertions go through accessible names and visible text (not
 * Tailwind classes) so cosmetic restyles, and the m4-backend health /
 * wiki-staleness additions, don't break them.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { WatcherStatus, WikiStatus } from "../api/client";
import type { Conversation } from "../conversationState";
import { Sidebar } from "./Sidebar";
import type { SidebarProps } from "./Sidebar";

const conversations: Conversation[] = [
  {
    id: "c1",
    title: "Kubernetes notes",
    messages: [
      { id: "m1", role: "user", content: "hi" },
      { id: "m2", role: "assistant", content: "hello" },
    ],
    artifacts: [],
  },
  {
    id: "c2",
    title: "Tax return",
    messages: [],
    artifacts: [
      { id: "a1", folderLabel: "Receipts", createdAt: "2026-07-20T00:00:00Z", files: [] },
    ],
  },
];

/** Render with no-op callbacks; each test overrides what it inspects. */
function renderSidebar(overrides: Partial<SidebarProps> = {}) {
  const props: SidebarProps = {
    theme: "light",
    health: null,
    conversations,
    activeId: "c1",
    view: "chat",
    googleDriveEnabled: false,
    onToggleTheme: vi.fn(),
    onNewChat: vi.fn(),
    onOpenGoogleDrive: vi.fn(),
    onSelectConversation: vi.fn(),
    onDeleteConversation: vi.fn(),
    onToggleSettings: vi.fn(),
    onToggleSources: vi.fn(),
    onToggleUpcoming: vi.fn(),
    attentionCount: 0,
    upcomingEnabled: true,
    ...overrides,
  };
  render(<Sidebar {...props} />);
  return props;
}

describe("Sidebar", () => {
  beforeEach(() => {
    vi.spyOn(api, "wikiStatus").mockResolvedValue({
      state: "idle",
      pages: 0,
      chunks: 0,
      last_compiled_at: null,
      error: null,
    } satisfies WikiStatus);
    vi.spyOn(api, "watcherStatus").mockResolvedValue({
      state: "idle",
      folder_path: "./workspace",
      last_event_path: null,
      error: null,
    } satisfies WatcherStatus);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("lists conversations with message and upload counts", () => {
    renderSidebar();

    expect(screen.getByText("Kubernetes notes")).toBeVisible();
    expect(screen.getByText("Tax return")).toBeVisible();
    expect(screen.getByText(/2 messages · 0 uploads/)).toBeVisible();
    expect(screen.getByText(/0 messages · 1 uploads/)).toBeVisible();
  });

  it("selects and deletes conversations independently", async () => {
    const props = renderSidebar();

    await userEvent.click(screen.getByText("Tax return"));
    expect(props.onSelectConversation).toHaveBeenCalledWith("c2");

    await userEvent.click(
      screen.getByRole("button", { name: "Delete conversation Kubernetes notes" }),
    );
    expect(props.onDeleteConversation).toHaveBeenCalledWith("c1");
    // Deleting must not also select the row (separate buttons, no bubbling).
    expect(props.onSelectConversation).toHaveBeenCalledTimes(1);
  });

  it("raises new-chat, sources, and settings callbacks", async () => {
    const props = renderSidebar();

    await userEvent.click(screen.getByRole("button", { name: /New chat/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Sources$/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Settings$/ }));

    expect(props.onNewChat).toHaveBeenCalledTimes(1);
    expect(props.onToggleSources).toHaveBeenCalledTimes(1);
    expect(props.onToggleSettings).toHaveBeenCalledTimes(1);
  });

  it("raises the upcoming callback", async () => {
    const props = renderSidebar();

    await userEvent.click(screen.getByRole("button", { name: "Upcoming" }));

    expect(props.onToggleUpcoming).toHaveBeenCalledTimes(1);
  });

  it("hides Upcoming entirely while Gmail reminders are off (#159)", () => {
    renderSidebar({ upcomingEnabled: false, attentionCount: 2 });

    expect(screen.queryByRole("button", { name: /Upcoming/ })).not.toBeInTheDocument();
    // The rest of the navigation is unaffected.
    expect(screen.getByRole("button", { name: /^Sources$/ })).toBeVisible();
  });

  it("badges Upcoming with the number of reminders needing attention", () => {
    renderSidebar({ attentionCount: 3 });
    // The count is part of the accessible name, not just a painted number.
    const button = screen.getByRole("button", {
      name: "Upcoming, 3 need attention",
    });
    expect(button).toHaveTextContent("3");

    cleanup();
    renderSidebar({ attentionCount: 0 });
    expect(screen.getByRole("button", { name: "Upcoming" })).not.toHaveTextContent("0");
  });

  it("labels the theme toggle by the theme it switches to", async () => {
    const light = renderSidebar();
    await userEvent.click(screen.getByRole("button", { name: "Switch to dark theme" }));
    expect(light.onToggleTheme).toHaveBeenCalledTimes(1);

    cleanup();
    renderSidebar({ theme: "dark" });
    expect(screen.getByRole("button", { name: "Switch to light theme" })).toBeVisible();
  });

  it("only offers Google Drive upload when the feature is enabled", async () => {
    renderSidebar();
    expect(
      screen.queryByRole("button", { name: /Upload Google Drive/ }),
    ).not.toBeInTheDocument();

    cleanup();
    const props = renderSidebar({ googleDriveEnabled: true });
    await userEvent.click(screen.getByRole("button", { name: /Upload Google Drive/ }));
    expect(props.onOpenGoogleDrive).toHaveBeenCalledTimes(1);
  });

  it("passes health through to the status dot", () => {
    renderSidebar({
      health: { status: "ok", version: "0.6.0", ollama: true, db: false },
    });
    // HealthDot exposes its summary as an accessible label.
    expect(screen.getByLabelText(/Ollama ok/)).toBeInTheDocument();
  });

  it("shows a neutral checking state before the first health probe", () => {
    renderSidebar({ health: null });
    expect(screen.getByLabelText("Checking")).toBeInTheDocument();
  });
});
