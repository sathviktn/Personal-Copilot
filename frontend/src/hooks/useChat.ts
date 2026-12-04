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
 * Chats persist in Postgres so they survive a refresh: on mount, existing
 * conversations load from `GET /conversations` (the first one hydrates its
 * full history immediately; the rest hydrate lazily on first selection). A
 * chat's backend row is only created on its *first* message — via
 * `POST /conversations` — so clicking "New chat" never litters the backend
 * with empty rows. Persistence is best-effort: a failed mirror write is
 * logged and swallowed rather than blocking the local chat experience.
 *
 * Answers stream (#167): `sendMessage` reads `POST /query/stream`, shows the
 * server's status ("searching" / "answering") until the first token, then
 * grows one assistant message in place as tokens arrive and replaces its
 * text with the authoritative `done` answer plus citations. The assistant
 * turn is persisted exactly once: on `done`, or on Stop with the partial
 * text. A failed answer is shown but not persisted (as before streaming).
 * If the stream cannot start at all (older backend, proxy refusing it) the
 * hook silently retries once with the JSON `POST /query`.
 *
 * Retrieval still searches the shared local pgvector corpus; per-conversation
 * artifacts are a UI memory of what was ingested from that chat, not a hard
 * retrieval boundary.
 */
import { useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { api } from "../api/client";
import type {
  IngestStatus,
  QueryMode,
  QueryRequest,
  QueryResponse,
  QuerySource,
} from "../api/client";
import { StreamUnavailableError, isAbortError } from "../api/queryStream";
import type { QueryStreamHandlers, StreamStage } from "../api/queryStream";
import {
  applyConversationUpdate,
  upsertAssistantMessage,
} from "../conversationState";
import type { Conversation, Message } from "../conversationState";

/** Readable text for a failed answer (ApiError already carries `detail`). */
function errorText(err: unknown): string {
  return err instanceof Error ? err.message : "query failed";
}

/**
 * Stream the answer, or fall back to the JSON endpoint when the stream
 * could not start (nothing has been shown yet, so retrying is invisible).
 */
async function fetchAnswer(
  req: QueryRequest,
  handlers: QueryStreamHandlers,
  signal: AbortSignal,
): Promise<QueryResponse> {
  try {
    return await api.queryStream(req, handlers, signal);
  } catch (err) {
    if (!(err instanceof StreamUnavailableError)) throw err;
    console.warn("Streaming unavailable; using POST /query", err);
    return api.query(req, signal);
  }
}

/** Map one persisted message row onto the UI's `Message` shape. */
function messageFromBackend(message: {
  id: string;
  role: string;
  content: string;
  sources: unknown;
}): Message {
  return {
    id: message.id,
    role: message.role === "assistant" ? "assistant" : "user",
    content: message.content,
    sources:
      message.role === "assistant"
        ? (message.sources as Message["sources"])
        : undefined,
  };
}

/** Create a new empty conversation. */
function createConversation(index: number): Conversation {
  return {
    id: crypto.randomUUID(),
    title: `New chat ${index}`,
    messages: [],
    artifacts: [],
  };
}

/**
 * Return whether a conversation is still the untouched placeholder state
 * — safe for "New chat" to silently reuse instead of stacking a new one.
 *
 * An un-hydrated backend chat's `messages` array is always `[]` regardless
 * of its real history, so `messages.length` alone can't answer this for a
 * chat that hasn't hydrated yet. `messageCount` (known instantly from the
 * `GET /conversations` summary, no hydration round-trip needed) is the
 * source of truth in that case instead.
 */
function isEmptyConversation(conversation: Conversation | undefined): boolean {
  if (!conversation) return false;
  const hasMessages =
    conversation.hydrated === false
      ? (conversation.messageCount ?? 0) > 0
      : conversation.messages.length > 0;
  return !hasMessages && conversation.artifacts.length === 0;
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
  /**
   * What the in-flight answer is waiting on before its first token
   * (`searching` / `answering`), or `null` once text is streaming in or
   * nothing is in flight.
   */
  streamStatus: StreamStage | null;
  /** Stop the in-flight answer, keeping whatever text has arrived. */
  stopGeneration: () => void;
  /** Attach to the transcript container; auto-scrolls on new messages. */
  scrollRef: RefObject<HTMLDivElement | null>;
  /** Switch the active conversation. */
  selectConversation: (id: string) => void;
  /**
   * Start a new chat. If the active chat is still the untouched placeholder
   * it is reused instead. Returns whether a new conversation was created.
   */
  newChat: () => boolean;
  /**
   * Delete a conversation locally and (when persisted) on the backend.
   * Deleting the last chat leaves a fresh empty placeholder; deleting the
   * active chat activates the next remaining one.
   */
  deleteConversation: (id: string) => Promise<void>;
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
  const [streamStatus, setStreamStatus] = useState<StreamStage | null>(null);
  // Controller of the in-flight answer; Stop aborts it.
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  const activeConversation =
    conversations.find((conversation) => conversation.id === activeId) ??
    conversations[0];

  // Keep the transcript pinned to the bottom as messages stream in or the
  // user switches chats. The last message's length is a dependency so the
  // view follows a streamed answer as it grows, not only new messages.
  const lastMessageLength =
    activeConversation?.messages.at(-1)?.content.length ?? 0;
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [activeConversation?.messages.length, lastMessageLength, loading, activeId]);

  // Leaving the page mid-answer closes the stream (and so stops generation).
  useEffect(() => () => abortRef.current?.abort(), []);

  // Load persisted conversations on mount. Each starts un-hydrated (summary
  // only); the first (active) one hydrates immediately since it's on screen,
  // the rest hydrate lazily when selected.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const { conversations: summaries } = await api.listConversations();
        if (cancelled || summaries.length === 0) return;
        const loaded: Conversation[] = summaries.map((row) => ({
          id: row.id,
          backendId: row.id,
          title: row.title,
          messages: [],
          artifacts: [],
          hydrated: false,
          messageCount: row.message_count,
        }));
        setConversations(loaded);
        const firstId = loaded[0]?.id;
        setActiveId(firstId ?? "");
        if (firstId) await hydrateConversation(firstId);
      } catch (err) {
        // Loading history is best-effort: a failed fetch just leaves the
        // fresh local placeholder chat in place.
        console.error("Failed to load conversations", err);
      }
    })();
    return () => {
      cancelled = true;
    };
    // Runs once on mount only; hydrateConversation is stable across renders.
  }, []);

  /** Fetch and merge one conversation's full history, once per chat. */
  async function hydrateConversation(id: string) {
    try {
      const detail = await api.getConversation(id);
      setConversations((prev) =>
        prev.map((conversation) =>
          conversation.id === id
            ? {
                ...conversation,
                title: detail.title,
                messages: detail.messages.map(messageFromBackend),
                hydrated: true,
                messageCount: detail.messages.length,
              }
            : conversation,
        ),
      );
    } catch (err) {
      console.error("Failed to load conversation history", err);
    }
  }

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
    const target = conversations.find((conversation) => conversation.id === id);
    if (target?.backendId && !target.hydrated) {
      void hydrateConversation(id);
    }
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

  async function deleteConversation(id: string) {
    const target = conversations.find((conversation) => conversation.id === id);
    if (!target) return;
    // Backend delete is best-effort: local removal must never block on it.
    if (target.backendId) {
      try {
        await api.deleteConversation(target.backendId);
      } catch (err) {
        console.error("Failed to delete persisted conversation", err);
      }
    }
    setConversations((prev) => {
      const remaining = prev.filter((conversation) => conversation.id !== id);
      // Never leave the UI with zero chats — replace the last one with a
      // fresh local placeholder (persisted lazily on its first message).
      const next = remaining.length > 0 ? remaining : [createConversation(1)];
      if (id === activeId) {
        setActiveId(next[0]!.id);
      }
      return next;
    });
  }

  async function sendMessage() {
    // Capture the originating chat so a slow response never lands in a chat
    // the user navigated to while the request was in flight.
    const chatId = activeId;
    const question = input.trim();
    if (!question || loading || !activeConversation) return;

    // A chat's backend row is created lazily on its first message so
    // "New chat" clicks never litter the backend with empty conversations.
    let backendId = activeConversation.backendId;
    if (!backendId) {
      try {
        const created = await api.createConversation();
        backendId = created.id;
        updateActiveConversation(
          (conversation) => ({ ...conversation, backendId, hydrated: true }),
          chatId,
        );
      } catch (err) {
        console.error("Failed to create persisted conversation", err);
      }
    }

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
    if (backendId) {
      api
        .appendMessage(backendId, { role: "user", content: question })
        .catch((err) => console.error("Failed to persist user message", err));
    }
    setInput("");
    await streamAnswer(chatId, backendId, {
      question,
      mode,
      ...queryHints(activeConversation),
    });
  }

  /**
   * Run one answer: stream it into a pending assistant message, then
   * settle it as done, stopped or failed. Persists the assistant turn at
   * most once (done, or stopped with text); failures are not persisted.
   */
  async function streamAnswer(
    chatId: string,
    backendId: string | undefined,
    req: QueryRequest,
  ) {
    const controller = new AbortController();
    abortRef.current = controller;
    const assistantId = crypto.randomUUID();
    let text = "";
    const patch = (fields: Partial<Message>) =>
      updateActiveConversation(
        (conversation) => upsertAssistantMessage(conversation, assistantId, fields),
        chatId,
      );
    const persist = (content: string, sources: QuerySource[]) => {
      if (!backendId) return;
      api
        .appendMessage(backendId, { role: "assistant", content, sources })
        .catch((err) => console.error("Failed to persist assistant message", err));
    };

    setLoading(true);
    setStreamStatus("searching");
    try {
      const res = await fetchAnswer(
        req,
        {
          // Status only matters until text shows; later repeats are ignored.
          onStatus: (stage) => {
            if (!text) setStreamStatus(stage);
          },
          onToken: (delta) => {
            text += delta;
            setStreamStatus(null);
            patch({ content: text, streaming: true });
          },
        },
        controller.signal,
      );
      // `done` is authoritative: it replaces the streamed text exactly.
      patch({ content: res.answer, sources: res.sources, streaming: false });
      persist(res.answer, res.sources);
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) {
        // Stopped: keep what arrived as-is; nothing arrived, nothing to keep.
        if (text) {
          patch({ content: text, streaming: false, stopped: true });
          persist(text, []);
        }
      } else if (text) {
        patch({ content: text, streaming: false, error: errorText(err) });
      } else {
        patch({ content: `Error: ${errorText(err)}`, streaming: false });
      }
    } finally {
      abortRef.current = null;
      setLoading(false);
      setStreamStatus(null);
    }
  }

  function stopGeneration() {
    abortRef.current?.abort();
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
    streamStatus,
    stopGeneration,
    scrollRef,
    selectConversation,
    newChat,
    deleteConversation,
    sendMessage,
    addArtifact,
  };
}
