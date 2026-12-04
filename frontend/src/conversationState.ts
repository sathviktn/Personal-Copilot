/**
 * Shared conversation state helpers for the app shell and tests.
 *
 * Keeping these pure functions outside `App.tsx` preserves Vite Fast Refresh's
 * component-only export rule while still giving async update behavior direct
 * unit coverage.
 */
import type { IngestFileResult, QuerySource } from "./api/client";

/** One entry in the chat transcript. */
export type Message = {
  /** Stable React key — generated client-side, never round-tripped. */
  id: string;
  /** Who said it. Drives bubble alignment in `ChatMessage`. */
  role: "user" | "assistant";
  /** Message body. Plain text for users, Markdown for the assistant. */
  content: string;
  /** Citations attached to an assistant message. Undefined for users. */
  sources?: QuerySource[];
  /** True while tokens are still arriving for this answer (#167). */
  streaming?: boolean;
  /**
   * The user pressed Stop: `content` is the partial answer as it was.
   * UI-only: the persisted row keeps the text but not this flag.
   */
  stopped?: boolean;
  /** Readable failure shown under a partial answer whose stream broke. */
  error?: string;
};

/** UI-side record of a folder ingested from a conversation. */
export type ConversationArtifact = {
  id: string;
  folderLabel: string;
  createdAt: string;
  files: IngestFileResult[];
};

/** One local chat conversation. */
export type Conversation = {
  id: string;
  title: string;
  messages: Message[];
  artifacts: ConversationArtifact[];
  /**
   * Id of the persisted `conversations` row backing this chat, once one
   * exists. Undefined until the first message is sent — a chat is only
   * persisted once it has content, so "New chat" clicks never litter the
   * backend with empty rows.
   */
  backendId?: string;
  /**
   * Whether `messages` reflects the full backend history. Conversations
   * loaded from `GET /conversations` start un-hydrated (summary only);
   * `selectConversation` fetches full history on first visit.
   */
  hydrated?: boolean;
  /**
   * Message count from the `GET /conversations` summary, known instantly
   * (no round-trip needed) even before this chat hydrates. Exists so
   * "is this chat actually empty?" never has to guess from `messages`
   * alone — an un-hydrated chat's `messages` is always `[]`, which would
   * otherwise be indistinguishable from a genuinely empty new chat.
   */
  messageCount?: number;
};

/** Apply a conversation update to the active chat or an explicit target chat. */
export function applyConversationUpdate(
  conversations: Conversation[],
  activeId: string,
  update: (conversation: Conversation) => Conversation,
  targetId: string = activeId,
): Conversation[] {
  return conversations.map((conversation) =>
    conversation.id === targetId ? update(conversation) : conversation,
  );
}

/**
 * Merge `patch` into the message `id`, appending an assistant message with
 * that id if it does not exist yet.
 *
 * A streamed answer is created on its first token and then grows in place
 * under one stable id, so React keeps the same bubble (no remount, no
 * flicker) while the Markdown re-renders with more text.
 */
export function upsertAssistantMessage(
  conversation: Conversation,
  id: string,
  patch: Partial<Message>,
): Conversation {
  const exists = conversation.messages.some((message) => message.id === id);
  const messages = exists
    ? conversation.messages.map((message) =>
        message.id === id ? { ...message, ...patch } : message,
      )
    : [
        ...conversation.messages,
        { id, role: "assistant" as const, content: "", ...patch },
      ];
  return { ...conversation, messages };
}

