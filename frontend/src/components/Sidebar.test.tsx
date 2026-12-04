/**
 * Tests for the left-rail `Sidebar`.
 *
 * The sidebar is presentational, but it mounts `KnowledgeBaseControls`, which polls
 * the wiki/watcher status endpoints — those are stubbed so no network is
 * touched. Assertions go through accessible names and visible text (not
 * Tailwind classes) so cosmetic restyles, and the m4-backend health /
 * wiki-staleness additions, don't break them.
 *
 * #186 added the collapsed icon rail (`collapsed` / `onToggleCollapsed`) and
 * replaced each row's trash button with a "More options" menu; both are
 * covered here through ARIA roles, names and states.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, within } from "@testing-library/react";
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
    onToggleIndexedFiles: vi.fn(),
    indexedSummary: "2 files, 5 passages, wiki not compiled",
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
    expect(screen.getByText(/0 messages · 1 upload$/)).toBeVisible();
  });

  it("shows the server's message count for a chat that is not opened yet (#188)", () => {
    renderSidebar({
      conversations: [
        ...conversations,
        {
          id: "c3",
          title: "Unopened chat",
          messages: [],
          artifacts: [],
          backendId: "c3",
          hydrated: false,
          messageCount: 4,
        },
        {
          id: "c4",
          title: "One-liner",
          messages: [],
          artifacts: [],
          backendId: "c4",
          hydrated: false,
          messageCount: 1,
        },
      ],
    });

    const unopened = screen.getByRole("button", { name: /^Unopened chat/ });
    expect(unopened).toHaveTextContent("4 messages · 0 uploads");
    // Singular reads as a sentence, not "1 messages".
    const single = screen.getByRole("button", { name: /^One-liner/ });
    expect(single).toHaveTextContent("1 message · 0 uploads");
  });

  it("selects and deletes conversations independently", async () => {
    const props = renderSidebar();

    await userEvent.click(screen.getByText("Tax return"));
    expect(props.onSelectConversation).toHaveBeenCalledWith("c2");

    await userEvent.click(
      screen.getByRole("button", { name: "More options for Kubernetes notes" }),
    );
    await userEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    expect(props.onDeleteConversation).toHaveBeenCalledWith("c1");
    // Deleting must not also select the row (separate buttons, no bubbling).
    expect(props.onSelectConversation).toHaveBeenCalledTimes(1);
  });

  it("no longer shows a bare trash button on chat rows (#186)", () => {
    renderSidebar();
    expect(
      screen.queryByRole("button", { name: /Delete conversation/ }),
    ).not.toBeInTheDocument();
  });

  it("opens a labelled row menu and moves focus into it", async () => {
    renderSidebar();
    const trigger = screen.getByRole("button", { name: "More options for Tax return" });
    expect(trigger).toHaveAttribute("aria-haspopup", "menu");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();

    await userEvent.click(trigger);

    const menu = screen.getByRole("menu", { name: "More options for Tax return" });
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(trigger).toHaveAttribute("aria-controls", menu.id);
    // Exactly one item for now: Delete.
    expect(within(menu).getAllByRole("menuitem")).toHaveLength(1);
    expect(within(menu).getByRole("menuitem", { name: "Delete" })).toHaveFocus();
  });

  it("closes the menu after choosing an item", async () => {
    const props = renderSidebar();
    await userEvent.click(screen.getByRole("button", { name: "More options for Tax return" }));

    await userEvent.click(screen.getByRole("menuitem", { name: "Delete" }));

    expect(props.onDeleteConversation).toHaveBeenCalledTimes(1);
    expect(props.onDeleteConversation).toHaveBeenCalledWith("c2");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("closes the menu on Escape and returns focus to its button", async () => {
    const props = renderSidebar();
    const trigger = screen.getByRole("button", { name: "More options for Tax return" });
    await userEvent.click(trigger);

    await userEvent.keyboard("{Escape}");

    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveFocus();
    expect(props.onDeleteConversation).not.toHaveBeenCalled();
  });

  it("closes the menu on an outside click", async () => {
    const props = renderSidebar();
    await userEvent.click(screen.getByRole("button", { name: "More options for Tax return" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("heading", { name: "Personal Copilot" }));

    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(props.onDeleteConversation).not.toHaveBeenCalled();
  });

  it("keeps only one row's menu open at a time", async () => {
    renderSidebar();
    const first = screen.getByRole("button", { name: "More options for Kubernetes notes" });
    const second = screen.getByRole("button", { name: "More options for Tax return" });

    await userEvent.click(first);
    await userEvent.click(second);

    expect(screen.getAllByRole("menu")).toHaveLength(1);
    expect(screen.getByRole("menu", { name: "More options for Tax return" })).toBeVisible();
    expect(first).toHaveAttribute("aria-expanded", "false");
    expect(second).toHaveAttribute("aria-expanded", "true");
  });

  it("toggles the menu closed when its button is clicked again", async () => {
    renderSidebar();
    const trigger = screen.getByRole("button", { name: "More options for Tax return" });

    await userEvent.click(trigger);
    await userEvent.click(trigger);

    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("works from the keyboard alone", async () => {
    const props = renderSidebar();
    const trigger = screen.getByRole("button", { name: "More options for Tax return" });
    trigger.focus();

    await userEvent.keyboard("{Enter}");
    const item = screen.getByRole("menuitem", { name: "Delete" });
    expect(item).toHaveFocus();

    // Arrow keys move between items (one item: focus stays on it).
    await userEvent.keyboard("{ArrowDown}");
    expect(item).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    expect(item).toHaveFocus();

    await userEvent.keyboard("{Enter}");
    expect(props.onDeleteConversation).toHaveBeenCalledWith("c2");
    expect(props.onSelectConversation).not.toHaveBeenCalled();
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

  describe("collapse toggle and icon rail (#186)", () => {
    it("offers a collapse toggle only when the shell allows collapsing", async () => {
      renderSidebar();
      expect(
        screen.queryByRole("button", { name: /Collapse sidebar|Expand sidebar/ }),
      ).not.toBeInTheDocument();

      cleanup();
      const onToggleCollapsed = vi.fn();
      renderSidebar({ onToggleCollapsed });
      const toggle = screen.getByRole("button", { name: "Collapse sidebar" });
      expect(toggle).toHaveAttribute("aria-expanded", "true");
      // aria-controls names the sidebar element itself.
      const controlled = document.getElementById(toggle.getAttribute("aria-controls") ?? "");
      expect(controlled).toContainElement(toggle);

      await userEvent.click(toggle);
      expect(onToggleCollapsed).toHaveBeenCalledTimes(1);
    });

    it("collapses to an icon rail with the essentials", async () => {
      const props = renderSidebar({
        collapsed: true,
        onToggleCollapsed: vi.fn(),
        googleDriveEnabled: true,
        attentionCount: 3,
      });

      const expand = screen.getByRole("button", { name: "Expand sidebar" });
      expect(expand).toHaveAttribute("aria-expanded", "false");
      expect(expand).toHaveAttribute("title", "Expand sidebar");

      // Icon buttons carry accessible names and matching tooltips.
      for (const name of ["New chat", "Sources", "Settings"]) {
        expect(screen.getByRole("button", { name })).toHaveAttribute("title", name);
      }
      const upcoming = screen.getByRole("button", { name: "Upcoming, 3 need attention" });
      expect(upcoming).toHaveTextContent("3");

      await userEvent.click(expand);
      await userEvent.click(screen.getByRole("button", { name: "New chat" }));
      await userEvent.click(screen.getByRole("button", { name: "Sources" }));
      await userEvent.click(screen.getByRole("button", { name: "Settings" }));
      await userEvent.click(upcoming);
      expect(props.onToggleCollapsed).toHaveBeenCalledTimes(1);
      expect(props.onNewChat).toHaveBeenCalledTimes(1);
      expect(props.onToggleSources).toHaveBeenCalledTimes(1);
      expect(props.onToggleSettings).toHaveBeenCalledTimes(1);
      expect(props.onToggleUpcoming).toHaveBeenCalledTimes(1);
    });

    it("hides the chat list, Drive, health and Knowledge base while collapsed", () => {
      renderSidebar({ collapsed: true, onToggleCollapsed: vi.fn(), googleDriveEnabled: true });

      expect(screen.queryByText("Kubernetes notes")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /More options/ })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Google Drive/ })).not.toBeInTheDocument();
      expect(screen.queryByLabelText("Checking")).not.toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: "Knowledge base" })).not.toBeInTheDocument();
      // Unmounted, not hidden: the wiki/watcher status polls don't run.
      expect(api.wikiStatus).not.toHaveBeenCalled();
      expect(api.watcherStatus).not.toHaveBeenCalled();
    });

    it("leaves Upcoming off the rail while Gmail reminders are off", () => {
      renderSidebar({ collapsed: true, onToggleCollapsed: vi.fn(), upcomingEnabled: false });
      expect(screen.queryByRole("button", { name: /Upcoming/ })).not.toBeInTheDocument();
    });

    it("marks the active view in both layouts", () => {
      renderSidebar({ view: "sources" });
      expect(screen.getByRole("button", { name: "Sources" })).toHaveAttribute("aria-current", "page");
      expect(screen.getByRole("button", { name: "Settings" })).not.toHaveAttribute("aria-current");

      cleanup();
      renderSidebar({ view: "settings", collapsed: true, onToggleCollapsed: vi.fn() });
      expect(screen.getByRole("button", { name: "Settings" })).toHaveAttribute("aria-current", "page");
      expect(screen.getByRole("button", { name: "Sources" })).not.toHaveAttribute("aria-current");
    });

    it("offers Indexed files in both layouts (#183)", async () => {
      const props = renderSidebar({ view: "knowledge" });
      const entry = await screen.findByRole("button", { name: /Indexed files/ });
      expect(entry).toHaveTextContent("2 files, 5 passages, wiki not compiled");
      expect(entry).toHaveAttribute("aria-current", "page");
      await userEvent.click(entry);
      expect(props.onToggleIndexedFiles).toHaveBeenCalledTimes(1);

      cleanup();
      const railProps = renderSidebar({ collapsed: true, onToggleCollapsed: vi.fn() });
      const railEntry = screen.getByRole("button", { name: "Indexed files" });
      expect(railEntry).toHaveAttribute("title", "Indexed files");
      await userEvent.click(railEntry);
      expect(railProps.onToggleIndexedFiles).toHaveBeenCalledTimes(1);
    });
  });
});
