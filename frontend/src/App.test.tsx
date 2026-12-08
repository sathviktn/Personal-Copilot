/**
 * Regression tests for root-level conversation state.
 *
 * These tests exercise async UI flows that are easy to miss with typecheck-only
 * coverage: delayed backend responses must update the chat that initiated the
 * request, even if the user navigates elsewhere before the request settles.
 */
import "@testing-library/jest-dom/vitest";

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import { api, ApiError, knowledgeApi, remindersApi } from "./api/client";
import type { GmailStatus, IngestStatus, QueryResponse, Reminder } from "./api/client";
import { applyConversationUpdate } from "./conversationState";

function installLocalStorageStub() {
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      clear: () => store.clear(),
      getItem: (key: string) => store.get(key) ?? null,
      removeItem: (key: string) => store.delete(key),
      setItem: (key: string, value: string) => store.set(key, value),
    },
  });
}

/**
 * Pretend the window is at least Tailwind's `lg` wide (or not). jsdom has no
 * `matchMedia`, which the shell reads as "narrow" (drawer layout).
 */
function installMatchMedia(wide: boolean) {
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: wide,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }),
  });
}

/** `/gmail/status` body for an enabled-but-not-connected backend. */
const GMAIL_NOT_CONNECTED: GmailStatus = {
  connected: false,
  reason: "not_connected",
  token_path: ".local/gmail.json",
  sync: {
    status: "idle",
    history_id_present: false,
    last_full_sync_at: null,
    last_partial_sync_at: null,
    last_error: null,
    is_syncing: false,
  },
};

/** Final `/ingest/status` for a one-file upload that succeeded. */
const INGEST_DONE: IngestStatus = {
  state: "done",
  progress: 100,
  folder_label: "Selected files",
  documents: 1,
  documents_done: 1,
  chunks: 3,
  files: [{ file_path: "notes.md", status: "ingested", chunks: 3, error: null }],
  error: null,
};

/**
 * Every user-facing string in the document: visible text plus the
 * attributes that become accessible names or hints.
 */
function allUserFacingText(): string[] {
  const attrs = Array.from(
    document.querySelectorAll("[aria-label], [title], [placeholder]"),
  ).flatMap((el) =>
    ["aria-label", "title", "placeholder"]
      .map((name) => el.getAttribute(name))
      .filter((value): value is string => value !== null),
  );
  return [document.body.textContent ?? "", ...attrs];
}

/** `/health` with every optional integration off: the default config. */
const HEALTH_GMAIL_OFF = {
  status: "ok",
  version: "test",
  ollama: true,
  db: true,
  features: { gmail: false, google_drive: false },
};

/** Turn Gmail on the way the backend reports it: `features.gmail` (#256). */
function gmailOn() {
  vi.spyOn(api, "health").mockResolvedValue({
    ...HEALTH_GMAIL_OFF,
    features: { gmail: true, google_drive: false },
  });
}

describe("App conversation async updates", () => {
  beforeEach(() => {
    installLocalStorageStub();
    localStorage.clear();
    // The first-run guide (#207) replaces the empty chat state; these tests
    // are about the shell, so they start past it. Its own block below clears it.
    localStorage.setItem("copilot_first_run_done", "true");
    vi.spyOn(api, "health").mockResolvedValue(HEALTH_GMAIL_OFF);
    // Conversation persistence is exercised in useChat.test.ts; here it
    // just needs to not hit the network.
    vi.spyOn(api, "listConversations").mockResolvedValue({
      conversations: [],
    });
    vi.spyOn(api, "createConversation").mockResolvedValue({
      id: "backend-test-id",
      title: "New chat",
      updated_at: "2026-07-20T00:00:00Z",
      message_count: 0,
    });
    // The Upcoming panel's hook polls from the shell; empty by default.
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [],
    });
    // Default configuration: Gmail is off (health says so, #256), and every
    // /gmail route would 404 if the shell asked, which it must not.
    vi.spyOn(api, "gmailStatus").mockRejectedValue(
      new ApiError("Not Found", 404, { detail: "Not Found" }),
    );
    // Indexed files (#183): an empty knowledge base unless a test says so.
    vi.spyOn(knowledgeApi, "summary").mockResolvedValue({
      files: 0,
      passages: 0,
      wiki: { state: "not_compiled", pages: 0, compiled_at: null },
    });
    vi.spyOn(knowledgeApi, "listFiles").mockResolvedValue({ files: [] });
    vi.spyOn(api, "appendMessage").mockResolvedValue({
      id: "msg-test-id",
      role: "user",
      content: "",
      sources: [],
      created_at: "2026-07-20T00:00:00Z",
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("keeps delayed query responses in the conversation that sent them", async () => {
    let resolveQuery: (response: QueryResponse) => void = () => undefined;
    vi.spyOn(api, "query").mockImplementation(
      () =>
        new Promise<QueryResponse>((resolve) => {
          resolveQuery = resolve;
        }),
    );

    render(<App />);

    const user = userEvent.setup();
    await user.type(
      screen.getByPlaceholderText(
        "Ask a question. Shift+Enter for a new line.",
      ),
      "Who is Robin?",
    );
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(api.query).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: /new chat/i }));

    await act(async () => {
      resolveQuery({
        answer: "Robin is an AI engineer.",
        sources: [],
      });
    });

    await waitFor(() =>
      expect(screen.queryByText("...")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Robin is an AI engineer.")).not.toBeInTheDocument();

    // ^ anchor: the row's delete button is also named "…Who is Robin?".
    await user.click(screen.getByRole("button", { name: /^who is robin/i }));

    const transcript = screen.getByText("Robin is an AI engineer.").closest("main");
    expect(transcript).not.toBeNull();
    expect(
      within(transcript as HTMLElement).getAllByText("Who is Robin?"),
    ).toHaveLength(2);
  });

  it("applies conversation updates to an explicit target conversation", () => {
    const next = applyConversationUpdate(
      [
        { id: "active", title: "Active", messages: [], artifacts: [] },
        { id: "target", title: "Target", messages: [], artifacts: [] },
      ],
      "active",
      (conversation) => ({ ...conversation, title: "Updated target" }),
      "target",
    );

    expect(next).toEqual([
      { id: "active", title: "Active", messages: [], artifacts: [] },
      { id: "target", title: "Updated target", messages: [], artifacts: [] },
    ]);
  });

  it("does not create another blank chat when the current chat is still empty", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);

    const user = userEvent.setup();
    expect(screen.getAllByRole("button", { name: /^new chat/i })).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: /^new chat$/i }));

    expect(screen.getAllByRole("button", { name: /^new chat/i })).toHaveLength(2);
  });

  it("shows a single ingest control that opens folder, file, and drive actions", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);
    const user = userEvent.setup();

    expect(screen.getAllByRole("button", { name: /ingest into this chat/i })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: /ingest into this chat/i }));
    expect(screen.getByRole("button", { name: /upload folder/i })).toBeVisible();
    expect(screen.getByRole("button", { name: /upload files/i })).toBeVisible();
    expect(screen.queryByRole("button", { name: /open google drive/i })).not.toBeInTheDocument();
  });

  it("hides google drive actions in a new chat while the feature is gated off", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);
    const user = userEvent.setup();

    expect(
      screen.getByText("Ask anything about your documents"),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^upload$/i }));
    expect(screen.getByRole("button", { name: /upload folder/i })).toBeVisible();
    expect(screen.getByRole("button", { name: /upload files/i })).toBeVisible();
    expect(screen.queryByRole("button", { name: /upload google drive/i })).not.toBeInTheDocument();
  });

  it("toggles theme and persists the selection", async () => {
    vi.spyOn(api, "query").mockResolvedValue({
      answer: "unused",
      sources: [],
    });

    render(<App />);
    const user = userEvent.setup();

    expect(screen.getByRole("button", { name: /switch to dark theme/i })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /switch to dark theme/i }));

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem("copilot_settings")).toContain('"theme":"dark"');
    expect(screen.getByRole("button", { name: /switch to light theme/i })).toBeInTheDocument();
  });

  it("opens the Upcoming panel from the sidebar and closes back to chat", async () => {
    const due: Reminder = {
      id: "r1",
      fact_id: "f1",
      title: "Southbank Energy: AUD 184.20 due 18 Dec 2026",
      state: "due",
      due_date: "2026-12-18",
      remind_at: "2026-12-16T22:00:00Z",
      snooze_until: null,
      overdue: false,
      is_autopay: true,
      payee: "Southbank Energy",
      amount: "184.20",
      currency: "AUD",
      confidence: "high",
      evidence: "Your bill of $184.20 is due on 18 December 2026.",
      sender: "billing@southbank.example",
      subject: "Your December bill",
      received_at: "2026-12-01T03:15:00Z",
      gmail_message_id: "18c0ffee",
      gmail_thread_id: "18c0ffee",
      created_at: "2026-12-01T03:20:00Z",
      updated_at: "2026-12-01T03:20:00Z",
    };
    vi.spyOn(remindersApi, "listReminders").mockResolvedValue({
      reminders: [due],
    });
    vi.spyOn(api, "gmailStatus").mockResolvedValue({
      ...GMAIL_NOT_CONNECTED,
      connected: true,
      reason: null,
    });
    gmailOn();

    render(<App />);
    const user = userEvent.setup();

    // The hook loads from the shell, so the badge is there before opening.
    await user.click(
      await screen.findByRole("button", { name: "Upcoming, 1 need attention" }),
    );

    expect(screen.getByRole("heading", { name: "Due (1)" })).toBeVisible();
    expect(screen.getByText("Southbank Energy")).toBeVisible();
    expect(screen.getByText("autopay")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Close upcoming" }));
    expect(
      screen.getByText("Ask anything about your documents"),
    ).toBeInTheDocument();
  });

  it("shows no internal milestone names anywhere in the shell (#159)", async () => {
    // Wiki/watcher status fail here (unmocked), which renders the panel's
    // error line too: that string must not leak jargon either.
    render(<App />);

    expect(
      await screen.findByText("Knowledge base status unavailable"),
    ).toBeInTheDocument();
    for (const text of allUserFacingText()) {
      expect(text).not.toMatch(/phase\s*\d/i);
    }
  });

  it("hides Upcoming and asks nothing of /gmail or /reminders while Gmail is off (#256)", async () => {
    render(<App />);

    await waitFor(() => expect(api.health).toHaveBeenCalled());
    // Let the health answer settle before asserting absence.
    await act(async () => undefined);
    expect(api.gmailStatus).not.toHaveBeenCalled();
    expect(remindersApi.listReminders).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: /upcoming/i }),
    ).not.toBeInTheDocument();
  });

  it("shows Upcoming once Gmail is enabled, even before it is connected", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(GMAIL_NOT_CONNECTED);
    gmailOn();

    render(<App />);

    expect(
      await screen.findByRole("button", { name: "Upcoming" }),
    ).toBeVisible();
  });

  it("collapses the empty Artifacts pane to a slim toggle", async () => {
    render(<App />);
    const user = userEvent.setup();

    expect(
      screen.queryByRole("heading", { name: "Artifacts" }),
    ).not.toBeInTheDocument();

    const show = screen.getAllByRole("button", { name: "Show artifacts" })[0];
    expect(show).toHaveAttribute("aria-expanded", "false");
    await user.click(show);
    expect(screen.getByRole("heading", { name: "Artifacts" })).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Hide artifacts" }));
    expect(
      screen.queryByRole("heading", { name: "Artifacts" }),
    ).not.toBeInTheDocument();
  });

  it("keeps the empty-state Upload working while the pane is collapsed", async () => {
    const pickerClick = vi
      .spyOn(HTMLInputElement.prototype, "click")
      .mockImplementation(() => undefined);

    render(<App />);
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: /^upload$/i }));
    await user.click(screen.getByRole("button", { name: /upload files/i }));

    // The picker input lives in the (collapsed) pane and is still mounted.
    expect(pickerClick).toHaveBeenCalledTimes(1);
    expect(pickerClick.mock.contexts[0]).toBe(
      screen.getByLabelText("Choose files to ingest"),
    );
  });

  it("opens the Artifacts pane when an upload starts and keeps it once files are added", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(INGEST_DONE);

    render(<App />);

    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [new File(["# Notes"], "notes.md")] },
    });

    // Visible as soon as the upload starts, so progress isn't hidden.
    expect(
      await screen.findByRole("heading", { name: "Artifacts" }),
    ).toBeVisible();
    expect(
      await screen.findByText(/^1 added/, {}, { timeout: 3000 }),
    ).toBeVisible();
    expect(screen.getByRole("heading", { name: "Artifacts" })).toBeVisible();
  });

  it("refreshes the indexed files view when an upload finishes (#183)", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue(INGEST_DONE);

    render(<App />);
    await waitFor(() => expect(knowledgeApi.listFiles).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: { files: [new File(["# Notes"], "notes.md")] },
    });

    await waitFor(() => expect(knowledgeApi.listFiles).toHaveBeenCalledTimes(2), {
      timeout: 3000,
    });
  });

  it("opens the indexed files view from the Knowledge base panel (#183)", async () => {
    vi.spyOn(knowledgeApi, "summary").mockResolvedValue({
      files: 1,
      passages: 3,
      wiki: { state: "stale", pages: 0, compiled_at: null },
    });
    vi.spyOn(knowledgeApi, "listFiles").mockResolvedValue({
      files: [
        {
          file_path: "notes/plan.md",
          passages: 3,
          indexed_at: "2026-12-04T01:00:00Z",
          has_wiki_page: false,
        },
      ],
    });

    render(<App />);
    const user = userEvent.setup();
    const entry = await screen.findByRole("button", {
      name: /Indexed files 1 file, 3 passages, wiki out of date/,
    });
    await user.click(entry);

    expect(await screen.findByRole("heading", { name: "Indexed files" })).toBeVisible();
    expect(screen.getByRole("button", { name: /notes\/plan\.md/ })).toBeVisible();
    // Opening the view re-reads the index, so it is never stale.
    expect(knowledgeApi.listFiles).toHaveBeenCalledTimes(2);

    await user.click(screen.getByRole("button", { name: "Close indexed files" }));
    expect(screen.queryByRole("heading", { name: "Indexed files" })).not.toBeInTheDocument();
  });

  it("opens the Artifacts pane for a partial upload and shows the skipped file", async () => {
    vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
    vi.spyOn(api, "ingestStatus").mockResolvedValue({
      ...INGEST_DONE,
      state: "partial",
      documents: 2,
      files: [
        ...INGEST_DONE.files,
        { file_path: "scan.pdf", status: "failed", chunks: 0, error: "No text found" },
      ],
    });

    render(<App />);

    fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
      target: {
        files: [new File(["# Notes"], "notes.md"), new File(["%PDF"], "scan.pdf")],
      },
    });

    expect(
      await screen.findByText("1 added · 1 skipped", {}, { timeout: 3000 }),
    ).toBeVisible();
    expect(screen.getByRole("heading", { name: "Artifacts" })).toBeVisible();
  });

  it("opens the sidebar as a drawer from the menu button and closes it on navigation", async () => {
    render(<App />);
    const user = userEvent.setup();

    const menu = screen.getByRole("button", { name: "Open menu" });
    expect(menu).toHaveAttribute("aria-expanded", "false");

    await user.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");

    await user.click(screen.getByRole("button", { name: /^Sources$/ }));
    expect(menu).toHaveAttribute("aria-expanded", "false");
  });

  it("closes the sidebar drawer with Escape", async () => {
    render(<App />);
    const user = userEvent.setup();

    const menu = screen.getByRole("button", { name: "Open menu" });
    await user.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");

    await user.keyboard("{Escape}");
    expect(menu).toHaveAttribute("aria-expanded", "false");
  });

  it("collapses the sidebar to a rail on wide screens and remembers it (#186)", async () => {
    installMatchMedia(true);
    try {
      render(<App />);
      const user = userEvent.setup();

      await user.click(screen.getByRole("button", { name: "Collapse sidebar" }));

      expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeVisible();
      expect(screen.queryByRole("heading", { name: "Knowledge base" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Sources" })).toBeVisible();

      // A reload restores the rail.
      cleanup();
      render(<App />);
      const expand = screen.getByRole("button", { name: "Expand sidebar" });

      await user.click(expand);
      expect(screen.getByRole("button", { name: "Collapse sidebar" })).toBeVisible();
      expect(screen.getByRole("heading", { name: "Knowledge base" })).toBeInTheDocument();
    } finally {
      Reflect.deleteProperty(window, "matchMedia");
    }
  });

  it("always shows the full sidebar in the small-screen drawer (#186)", async () => {
    installMatchMedia(false);
    localStorage.setItem("copilot_sidebar_collapsed", "true");
    try {
      render(<App />);
      const user = userEvent.setup();

      await user.click(screen.getByRole("button", { name: "Open menu" }));

      expect(screen.getByRole("heading", { name: "Knowledge base" })).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /Collapse sidebar|Expand sidebar/ }),
      ).not.toBeInTheDocument();
    } finally {
      Reflect.deleteProperty(window, "matchMedia");
    }
  });

  describe("first-run guide (#207)", () => {
    beforeEach(() => localStorage.removeItem("copilot_first_run_done"));

    it("shows on an empty knowledge base and leads to the first question", async () => {
      vi.spyOn(api, "ingestUpload").mockResolvedValue({ status: "started" });
      vi.spyOn(api, "ingestStatus").mockResolvedValue(INGEST_DONE);
      const summary = vi.spyOn(knowledgeApi, "summary");
      render(<App />);
      const user = userEvent.setup();

      const guide = await screen.findByRole("region", { name: "Get started" });
      expect(screen.queryByText("Ask anything about your documents")).not.toBeInTheDocument();
      // Readiness comes from /health (the mock has no `models`, so those
      // two rows stay unknown rather than "missing").
      expect(within(guide).getAllByText("Running")).toHaveLength(2);

      // Step 2 reuses the shared IngestPanel picker in the Artifacts pane.
      const pickerClick = vi.spyOn(HTMLInputElement.prototype, "click").mockImplementation(() => undefined);
      await user.click(within(guide).getByRole("button", { name: "Choose files" }));
      expect(pickerClick.mock.contexts[0]).toBe(screen.getByLabelText("Choose files to ingest"));
      pickerClick.mockRestore();

      summary.mockResolvedValue({
        files: 1,
        passages: 3,
        wiki: { state: "not_compiled", pages: 0, compiled_at: null },
      });
      vi.spyOn(knowledgeApi, "listFiles").mockResolvedValue({
        files: [{ file_path: "notes.md", passages: 3, indexed_at: "", has_wiki_page: false }],
      });
      fireEvent.change(screen.getByLabelText("Choose files to ingest"), {
        target: { files: [new File(["# Notes"], "notes.md")] },
      });

      // Indexed: step 3's prompt fills the composer; nothing is sent for the user.
      const prompt = await screen.findByRole(
        "button",
        { name: "Summarise the key points of notes.md" },
        { timeout: 3000 },
      );
      await waitFor(() => expect(localStorage.getItem("copilot_first_run_done")).toBe("true"));
      await user.click(prompt);
      expect(screen.getByPlaceholderText(/Ask a question/)).toHaveValue(
        "Summarise the key points of notes.md",
      );
      expect(screen.getByRole("region", { name: "Get started" })).toBeVisible();
    });

    it("an existing user with indexed files never sees it", async () => {
      vi.spyOn(knowledgeApi, "summary").mockResolvedValue({
        files: 2,
        passages: 9,
        wiki: { state: "not_compiled", pages: 0, compiled_at: null },
      });
      render(<App />);

      expect(await screen.findByText("Ask anything about your documents")).toBeVisible();
      await waitFor(() => expect(knowledgeApi.summary).toHaveBeenCalled());
      expect(screen.queryByRole("region", { name: "Get started" })).not.toBeInTheDocument();
    });

    it("stays dismissed after a reload", async () => {
      const first = render(<App />);
      const user = userEvent.setup();
      await user.click(
        within(await screen.findByRole("region", { name: "Get started" })).getByRole("button", {
          name: "Skip guide",
        }),
      );
      expect(screen.queryByRole("region", { name: "Get started" })).not.toBeInTheDocument();
      expect(screen.getByText("Ask anything about your documents")).toBeVisible();
      first.unmount();

      render(<App />);
      await waitFor(() => expect(knowledgeApi.summary).toHaveBeenCalledTimes(2));
      expect(screen.queryByRole("region", { name: "Get started" })).not.toBeInTheDocument();
    });
  });
});
