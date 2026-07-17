/**
 * Conversation + chat-transcript hook.
 *
 * Owns the full multi-conversation state: the conversation list, the active
 * chat, the composer input/mode, the in-flight query flag, and the transcript
 * auto-scroll ref. The load-bearing behaviour is that `sendMessage` captures
 * the originating chat id before awaiting `/query`, so a delayed backend
 * response always lands in the conversation that asked — even if the user
 * switched chats meanwhile (covered by `App.test.tsx`).
 *
 * Retrieval still searches the shared local pgvector corpus; per-conversation
 * artifacts are a UI memory of what was ingested from that chat, not a hard
 * retrieval boundary.
 */
import { useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { api, ApiError } from "../api/client";
import type { IngestStatus, QueryMode } from "../api/client";
import { applyConversationUpdate } from "../conversationState";
import type { Conversation, Message } from "../conversationState";

/** Create a new empty conversation. */
function createConversation(index: number): Conversation {
  return {
    id: crypto.randomUUID(),
    title: `New chat ${index}`,
    messages: [],
    artifacts: [],
  };
}

/** Return whether a conversation is still the untouched placeholder state. */
function isEmptyConversation(conversation: Conversation | undefined): boolean {
  if (!conversation) return false;
  return (
    conversation.messages.length === 0 && conversation.artifacts.length === 0
  );
}

/** Build compact retrieval hints for vague follow-up questions. */
function queryHints(conversation: Conversation) {
  const recentMessages = conversation.messages
    .slice(-6)
    .map((message) => `${message.role}: ${message.content}`)
    .join("\n");
  const artifactFiles = conversation.artifacts
    .flatMap((artifact) => artifact.files)
    .filter((file) => file.status === "ingested")
    .map((file) => file.file_path);

  return {
    conversation_context: recentMessages || undefined,
    artifact_files: artifactFiles,
  };
}

/** Narrow interface returned by `useChat`. */
export interface UseChatResult {
  /** All conversations, newest first for freshly-created chats. */
  conversations: Conversation[];
  /** Id of the currently selected conversation. */
  activeId: string;
  /** The selected conversation (falls back to the first one). */
  activeConversation: Conversation | undefined;
  /** Composer text. */
  input: string;
  setInput: (value: string) => void;
  /** Retrieval depth for `/query`. */
  mode: QueryMode;
  setMode: (mode: QueryMode) => void;
  /** Whether a `/query` request is in flight. */
  loading: boolean;
  /** Attach to the transcript container; auto-scrolls on new messages. */
  scrollRef: RefObject<HTMLDivElement | null>;
  /** Switch the active conversation. */
  selectConversation: (id: string) => void;
  /**
   * Start a new chat. If the active chat is still the untouched placeholder
   * it is reused instead. Returns whether a new conversation was created.
   */
  newChat: () => boolean;
  /** Submit the composer input as a question to `/query`. */
  sendMessage: () => Promise<void>;
  /** Record an ingest result as an artifact on the active conversation. */
  addArtifact: (status: IngestStatus) => void;
}

/**
 * Own conversations, composer state, query submission, and auto-scroll.
 */
export function useChat(): UseChatResult {
  const [conversations, setConversations] = useState<Conversation[]>(() => [
    createConversation(1),
  ]);
  const [activeId, setActiveId] = useState(() => conversations[0]?.id ?? "");
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<QueryMode>("medium");
  const [loading, setLoading] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);

  const activeConversation =
    conversations.find((conversation) => conversation.id === activeId) ??
    conversations[0];

  // Keep the transcript pinned to the bottom as messages stream in or the
  // user switches chats.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [activeConversation?.messages.length, loading, activeId]);

  function updateActiveConversation(
    update: (conversation: Conversation) => Conversation,
    targetId: string = activeId,
  ) {
    setConversations((prev) =>
      applyConversationUpdate(prev, activeId, update, targetId),
    );
  }

  function selectConversation(id: string) {
    setActiveId(id);
  }

  function newChat(): boolean {
    if (isEmptyConversation(activeConversation)) {
      // Reuse the untouched placeholder instead of stacking blank chats.
      setInput("");
      return false;
    }
    const next = createConversation(conversations.length + 1);
    setConversations((prev) => [next, ...prev]);
    setActiveId(next.id);
    setInput("");
    return true;
  }

  async function sendMessage() {
    // Capture the originating chat so a slow response never lands in a chat
    // the user navigated to while the request was in flight.
    const chatId = activeId;
    const question = input.trim();
    if (!question || loading || !activeConversation) return;
    const userMsg: Message = {
      id: crypto.randomUUID(),
      role: "user",
      content: question,
    };
    updateActiveConversation(
      (conversation) => ({
        ...conversation,
        // First message titles the chat (truncated for the sidebar).
        title:
          conversation.messages.length === 0
            ? question.slice(0, 42)
            : conversation.title,
        messages: [...conversation.messages, userMsg],
      }),
      chatId,
    );
    setInput("");
    setLoading(true);
    try {
      const res = await api.query({
        question,
        mode,
        ...queryHints(activeConversation),
      });
      updateActiveConversation(
        (conversation) => ({
          ...conversation,
          messages: [
            ...conversation.messages,
            {
              id: crypto.randomUUID(),
              role: "assistant",
              content: res.answer,
              sources: res.sources,
            },
          ],
        }),
        chatId,
      );
    } catch (err) {
      const message =
        err instanceof ApiError
          ? `Error: ${err.message}`
          : err instanceof Error
            ? `Error: ${err.message}`
            : "Error: query failed";
      updateActiveConversation(
        (conversation) => ({
          ...conversation,
          messages: [
            ...conversation.messages,
            { id: crypto.randomUUID(), role: "assistant", content: message },
          ],
        }),
        chatId,
      );
    } finally {
      setLoading(false);
    }
  }

  function addArtifact(status: IngestStatus) {
    updateActiveConversation((conversation) => ({
      ...conversation,
      artifacts: [
        {
          id: crypto.randomUUID(),
          folderLabel: status.folder_label ?? "Selected folder",
          createdAt: new Date().toISOString(),
          files: status.files,
        },
        ...conversation.artifacts,
      ],
    }));
  }

  return {
    conversations,
    activeId,
    activeConversation,
    input,
    setInput,
    mode,
    setMode,
    loading,
    scrollRef,
    selectConversation,
    newChat,
    sendMessage,
    addArtifact,
  };
}
