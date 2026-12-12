/**
 * Tests for the centre chat pane.
 *
 * `ChatView` is controlled: every piece of state (input, mode, menus,
 * loading) is a prop and every interaction is a callback, so tests render
 * it with fixtures and assert on what is shown and which callbacks fire.
 * The folder/file pickers are reached through an `IngestPanelHandle` ref,
 * which is stubbed with spies.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Conversation } from "../conversationState";
import { ChatView } from "./ChatView";
import type { ChatViewProps } from "./ChatView";
import type { IngestPanelHandle } from "./IngestPanel";

const emptyConversation: Conversation = {
  id: "c1",
  title: "New chat",
  messages: [],
  artifacts: [],
};

const answeredConversation: Conversation = {
  id: "c2",
  title: "Kubernetes notes",
  messages: [
    { id: "m1", role: "user", content: "What is a pod?" },
    {
      id: "m2",
      role: "assistant",
      content: "A pod is the smallest deployable unit.",
      sources: [{ file_path: "notes/k8s/pods.md", score: 0.91 }],
    },
  ],
  artifacts: [],
};

/** Ref whose picker methods are spies, standing in for `IngestPanel`. */
function pickerRef() {
  const ref = createRef<IngestPanelHandle | null>() as { current: IngestPanelHandle | null };
  ref.current = {
    openFolderPicker: vi.fn(),
    openFilePicker: vi.fn(),
  } as unknown as IngestPanelHandle;
  return ref;
}

function renderChat(overrides: Partial<ChatViewProps> = {}) {
  const props: ChatViewProps = {
    conversation: emptyConversation,
    loading: false,
    input: "",
    mode: "medium",
    thinking: false,
    scrollRef: createRef<HTMLDivElement>(),
    ingestMenuOpen: false,
    emptyUploadMenuOpen: false,
    googleDriveEnabled: false,
    ingestPanelRef: pickerRef(),
    onInputChange: vi.fn(),
    onModeChange: vi.fn(),
    onThinkingChange: vi.fn(),
    onSend: vi.fn(),
    onStop: vi.fn(),
    onToggleIngestMenu: vi.fn(),
    onCloseIngestMenu: vi.fn(),
    onCloseEmptyUploadMenu: vi.fn(),
    onOpenLocalUploadMenu: vi.fn(),
    onOpenGoogleDrive: vi.fn(),
    ...overrides,
  };
  render(<ChatView {...props} />);
  return props;
}

const composer = () =>
  screen.getByPlaceholderText("Ask a question. Shift+Enter for a new line.");

describe("ChatView", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows the empty state for a conversation with no messages", () => {
    renderChat();
    expect(screen.getByText("Ask anything about your documents")).toBeVisible();
    expect(screen.getByRole("button", { name: /^Upload$/ })).toBeVisible();
  });

  it("shows the first-run guide instead of the empty state when given one (#207)", () => {
    renderChat({ firstRunGuide: <section aria-label="Get started">guide</section> });
    expect(screen.getByRole("region", { name: "Get started" })).toBeVisible();
    expect(screen.queryByText("Ask anything about your documents")).not.toBeInTheDocument();
    // The composer stays usable: the guide is not a modal.
    expect(composer()).toBeEnabled();
  });

  it("never shows the first-run guide over a transcript (#207)", () => {
    renderChat({
      conversation: answeredConversation,
      firstRunGuide: <section aria-label="Get started">guide</section>,
    });
    expect(screen.queryByRole("region", { name: "Get started" })).not.toBeInTheDocument();
  });

  it("says the history is loading instead of showing an empty chat (#188)", () => {
    renderChat({
      conversation: {
        id: "c3",
        title: "Saved chat",
        messages: [],
        artifacts: [],
        backendId: "c3",
        hydrated: false,
        messageCount: 4,
      },
    });
    expect(screen.getByRole("status")).toHaveTextContent("Loading messages");
    expect(screen.queryByText("Ask anything about your documents")).not.toBeInTheDocument();
  });

  it("says when a saved chat's history could not load (#188)", () => {
    renderChat({
      conversation: {
        id: "c3",
        title: "Saved chat",
        messages: [],
        artifacts: [],
        backendId: "c3",
        hydrated: false,
        messageCount: 4,
        loadFailed: true,
      },
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn't load this chat's messages",
    );
    expect(screen.queryByText("Ask anything about your documents")).not.toBeInTheDocument();
  });

  it("falls back to a 'New chat' title when no conversation is active", () => {
    renderChat({ conversation: undefined });
    expect(screen.getByRole("heading", { name: "New chat" })).toBeVisible();
  });

  it("renders the transcript with citations for assistant answers", () => {
    renderChat({ conversation: answeredConversation });

    expect(screen.getByRole("heading", { name: "Kubernetes notes" })).toBeVisible();
    expect(screen.getByText("What is a pod?")).toBeVisible();
    expect(screen.getByText("A pod is the smallest deployable unit.")).toBeVisible();
    // SourceCard shows the basename and a rounded "% match" badge.
    expect(screen.getByText("pods.md")).toBeVisible();
    expect(screen.getByText("91% match")).toBeVisible();
    expect(screen.queryByText("Ask anything about your documents")).not.toBeInTheDocument();
  });

  it("announces an accessible waiting status and locks the composer while loading", () => {
    renderChat({ conversation: answeredConversation, loading: true, input: "next" });

    // #160: a labelled live region, not a bare "..." bubble.
    expect(screen.getByRole("status")).toHaveTextContent("Searching your documents…");
    expect(screen.queryByText("...")).not.toBeInTheDocument();
    expect(composer()).toBeDisabled();
    expect(screen.getByRole("combobox")).toBeDisabled();
    // #167: while an answer is in flight Send becomes Stop.
    expect(screen.queryByRole("button", { name: /Send/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Stop/ })).toBeEnabled();
  });

  it("Stop calls onStop while an answer is in flight", async () => {
    const props = renderChat({ conversation: answeredConversation, loading: true });

    await userEvent.click(screen.getByRole("button", { name: /Stop/ }));

    expect(props.onStop).toHaveBeenCalledTimes(1);
  });

  it("names the step before the first token: searching, then writing", () => {
    renderChat({ conversation: answeredConversation, loading: true, waitingStatus: "answering" });
    expect(screen.getByRole("status")).toHaveTextContent("Writing the answer…");
    cleanup();

    renderChat({ conversation: answeredConversation, loading: true, waitingStatus: "searching" });
    expect(screen.getByRole("status")).toHaveTextContent("Searching your documents…");
  });

  it("says it is searching again when the first search fell short (#171)", () => {
    renderChat({ conversation: answeredConversation, loading: true, waitingStatus: "searching_again" });
    expect(screen.getByRole("status")).toHaveTextContent("Searching again…");
  });

  it("hides the waiting status once tokens are streaming in", () => {
    renderChat({ conversation: answeredConversation, loading: true, waitingStatus: null });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows no waiting status when idle", () => {
    renderChat({ conversation: answeredConversation });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("disables Send for whitespace-only input", () => {
    renderChat({ input: "   " });
    expect(screen.getByRole("button", { name: /Send/ })).toBeDisabled();
  });

  it("forwards typing, mode changes, and Send clicks", async () => {
    const props = renderChat({ input: "hello" });

    fireEvent.change(composer(), { target: { value: "hello!" } });
    expect(props.onInputChange).toHaveBeenCalledWith("hello!");

    await userEvent.selectOptions(screen.getByRole("combobox"), "high");
    expect(props.onModeChange).toHaveBeenCalledWith("high");

    await userEvent.click(screen.getByRole("button", { name: /Send/ }));
    expect(props.onSend).toHaveBeenCalledTimes(1);
  });

  it("shows the thinking switch and flips it (#291)", async () => {
    const props = renderChat({ thinking: false });
    const toggle = screen.getByRole("switch", { name: "Thinking" });

    expect(toggle).toHaveAttribute("aria-checked", "false");
    await userEvent.click(toggle);
    expect(props.onThinkingChange).toHaveBeenCalledWith(true);
  });

  it("marks the switch on and locks it while an answer is coming (#291)", () => {
    renderChat({ thinking: true, loading: true });
    const toggle = screen.getByRole("switch", { name: "Thinking" });

    expect(toggle).toHaveAttribute("aria-checked", "true");
    expect(toggle).toBeDisabled();
  });

  it("sends on Enter but not on Shift+Enter", () => {
    const props = renderChat({ input: "hello" });

    fireEvent.keyDown(composer(), { key: "Enter", shiftKey: true });
    expect(props.onSend).not.toHaveBeenCalled();

    fireEvent.keyDown(composer(), { key: "Enter" });
    expect(props.onSend).toHaveBeenCalledTimes(1);
  });

  it("opens pickers from the composer ingest menu and closes it", async () => {
    const ingestPanelRef = pickerRef();
    const props = renderChat({ ingestMenuOpen: true, ingestPanelRef });

    await userEvent.click(screen.getByRole("button", { name: "Ingest into this chat" }));
    expect(props.onToggleIngestMenu).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getAllByRole("button", { name: /Upload folder/ })[0]);
    await userEvent.click(screen.getAllByRole("button", { name: /Upload files/ })[0]);

    expect(ingestPanelRef.current?.openFolderPicker).toHaveBeenCalledTimes(1);
    expect(ingestPanelRef.current?.openFilePicker).toHaveBeenCalledTimes(1);
    expect(props.onCloseIngestMenu).toHaveBeenCalledTimes(2);
  });

  it("opens pickers from the empty-state upload menu", async () => {
    const ingestPanelRef = pickerRef();
    const props = renderChat({ emptyUploadMenuOpen: true, ingestPanelRef });

    await userEvent.click(screen.getByRole("button", { name: /^Upload$/ }));
    expect(props.onOpenLocalUploadMenu).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: /Upload folder/ }));
    await userEvent.click(screen.getByRole("button", { name: /Upload files/ }));

    expect(ingestPanelRef.current?.openFolderPicker).toHaveBeenCalledTimes(1);
    expect(ingestPanelRef.current?.openFilePicker).toHaveBeenCalledTimes(1);
    expect(props.onCloseEmptyUploadMenu).toHaveBeenCalledTimes(2);
  });

  it("offers Google Drive entry points only when enabled", async () => {
    renderChat({ ingestMenuOpen: true });
    expect(screen.queryByRole("button", { name: /Google Drive/ })).not.toBeInTheDocument();

    cleanup();
    const props = renderChat({ ingestMenuOpen: true, googleDriveEnabled: true });
    await userEvent.click(screen.getByRole("button", { name: /Upload Google Drive/ }));
    await userEvent.click(screen.getByRole("button", { name: /Open Google Drive/ }));
    expect(props.onOpenGoogleDrive).toHaveBeenCalledTimes(2);
  });
});
