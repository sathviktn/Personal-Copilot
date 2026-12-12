/**
 * Center pane: chat header, transcript, empty-state upload actions, and the
 * composer with its ingest menu.
 *
 * Renders as a fragment so the header/transcript/composer remain direct flex
 * children of the shell's `<main>`. Chat state (messages, input, loading)
 * lives in `hooks/useChat.ts`; the open/closed state of the two upload menus
 * stays in the shell because the Google Drive upload flow closes them from
 * outside this component. Folder/file pickers are opened through the shared
 * `IngestPanel` imperative handle mounted in the artifact rail.
 *
 * On a first run the shell passes `firstRunGuide` (#207), which takes the
 * empty state's place inside the scrolling transcript area. The composer
 * stays live underneath, so the guide never blocks the app.
 */
import type { ReactNode, RefObject } from "react";
import {
  Brain,
  ChevronDown,
  FileUp,
  FolderOpen,
  Link2,
  MessageSquareText,
  SendHorizonal,
  Square,
  UploadCloud,
} from "lucide-react";
import type { QueryMode } from "../api/client";
import type { StreamStage } from "../api/queryStream";
import {
  conversationMessageCount,
  needsHydration,
} from "../conversationState";
import type { Conversation } from "../conversationState";
import { ChatMessage } from "./ChatMessage";
import type { IngestPanelHandle } from "./IngestPanel";
import { buttonClass, cx, iconButtonClass, skeletonClass } from "./ui/styles";

/**
 * What the transcript announces before the first token (#160, #167).
 * Retrieval runs first and the local model then writes the answer; the
 * stream's `status` events say which, so the label names the step the user
 * can picture instead of a bare "...". Once text streams in, the growing
 * answer itself is the progress indicator and this row disappears.
 */
const WAITING_LABELS: Record<StreamStage, string> = {
  searching: "Searching your documents…",
  // The agentic check found the first passages lacking (#171).
  searching_again: "Searching again…",
  answering: "Writing the answer…",
};

/** Classes for one row of a popover menu (upload folder, upload files). */
const MENU_ITEM =
  "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-text transition-colors duration-150 hover:bg-surface-hover";
/** Classes for a small popover menu panel. */
const MENU_PANEL = "z-10 w-56 animate-panel-in space-y-1 rounded-lg border border-border bg-surface-raised p-1.5 shadow-overlay";

/**
 * Accessible waiting row shown in place of the assistant's answer.
 *
 * `role="status"` is an implicit polite live region, so screen readers
 * announce the label once without interrupting. Below the label, skeleton
 * lines hold the place the answer will take, so the layout does not jump
 * when text arrives (decorative, `aria-hidden`).
 */
function WaitingStatus({ stage }: { stage: StreamStage }) {
  return (
    <div className="max-w-[72ch] animate-message-in space-y-2">
      <div role="status" className="flex items-center gap-2 text-sm text-text-muted">
        <span className="h-2 w-2 animate-skeleton rounded-full bg-accent" aria-hidden="true" />
        <span>{WAITING_LABELS[stage]}</span>
      </div>
      <div className="space-y-2" aria-hidden="true">
        <div className={cx(skeletonClass(), "h-3 w-11/12")} />
        <div className={cx(skeletonClass(), "h-3 w-3/4")} />
      </div>
    </div>
  );
}

/**
 * Shown instead of the empty state while a saved chat's history is loading,
 * or after loading it failed (#188), so a chat with messages never looks
 * empty. Loading is a polite `status` over a skeleton of the transcript;
 * failure is an `alert`. Selecting the chat again retries the load.
 */
function HistoryNotice({ failed }: { failed: boolean }) {
  if (failed) {
    return (
      <div role="alert" className="flex h-full items-center justify-center text-center text-sm text-text-muted">
        Couldn't load this chat's messages. Select the chat again to retry.
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <div role="status" className="text-sm text-text-muted">
        Loading messages…
      </div>
      <div className="space-y-4" aria-hidden="true">
        <div className={cx(skeletonClass(), "ml-auto h-9 w-48 rounded-lg")} />
        <div className="max-w-[72ch] space-y-2">
          <div className={cx(skeletonClass(), "h-3 w-full")} />
          <div className={cx(skeletonClass(), "h-3 w-5/6")} />
          <div className={cx(skeletonClass(), "h-3 w-2/3")} />
        </div>
      </div>
    </div>
  );
}

/** Props for {@link ChatView}. */
export interface ChatViewProps {
  /** The conversation being displayed (undefined only in degenerate state). */
  conversation: Conversation | undefined;
  /** Whether a `/query` request is in flight. */
  loading: boolean;
  /**
   * Stage to announce while loading, before the first token. `null` hides
   * the row (text is streaming in); omitted means "searching".
   */
  waitingStatus?: StreamStage | null;
  /** Controlled composer text. */
  input: string;
  /** Controlled retrieval-depth selection. */
  mode: QueryMode;
  /** Whether the model thinks before answering (#291). */
  thinking: boolean;
  /** Transcript container ref — the chat hook auto-scrolls it. */
  scrollRef: RefObject<HTMLDivElement | null>;
  /** Whether the composer's ingest menu is open. */
  ingestMenuOpen: boolean;
  /** Whether the empty-state upload menu is open. */
  emptyUploadMenuOpen: boolean;
  /** Whether the Google Drive feature is compiled in. */
  googleDriveEnabled: boolean;
  /** Imperative handle for opening folder/file pickers. */
  ingestPanelRef: RefObject<IngestPanelHandle | null>;
  onInputChange: (value: string) => void;
  onModeChange: (mode: QueryMode) => void;
  onThinkingChange: (thinking: boolean) => void;
  onSend: () => void;
  /** Stop the in-flight answer (the Send button becomes Stop meanwhile). */
  onStop: () => void;
  /** Toggle the composer ingest menu. */
  onToggleIngestMenu: () => void;
  onCloseIngestMenu: () => void;
  onCloseEmptyUploadMenu: () => void;
  /** Toggle the empty-state local upload menu (closing other popovers). */
  onOpenLocalUploadMenu: () => void;
  onOpenGoogleDrive: () => void;
  /**
   * First-run guide (#207) shown instead of the empty state while the chat
   * has no messages; omitted once the first run is over or dismissed.
   */
  firstRunGuide?: ReactNode;
}

/** Chat transcript and composer for the active conversation. */
export function ChatView({
  conversation,
  loading,
  waitingStatus = "searching",
  input,
  mode,
  thinking,
  scrollRef,
  ingestMenuOpen,
  emptyUploadMenuOpen,
  googleDriveEnabled,
  ingestPanelRef,
  onInputChange,
  onModeChange,
  onThinkingChange,
  onSend,
  onStop,
  onToggleIngestMenu,
  onCloseIngestMenu,
  onCloseEmptyUploadMenu,
  onOpenLocalUploadMenu,
  onOpenGoogleDrive,
  firstRunGuide,
}: ChatViewProps) {
  function handleKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      onSend();
    }
  }

  return (
    <>
      <div className="border-b border-border px-6 py-3">
        <h2 className="truncate text-sm font-semibold text-text">
          {conversation?.title ?? "New chat"}
        </h2>
        <p className="text-xs text-text-muted">
          Searches the shared local knowledge base from all added sources.
        </p>
      </div>

      <div
        ref={scrollRef}
        className="flex-1 space-y-6 overflow-y-auto px-3 py-6 sm:px-6"
      >
        {conversation &&
        needsHydration(conversation) &&
        conversationMessageCount(conversation) > 0 ? (
          <HistoryNotice failed={conversation.loadFailed === true} />
        ) : (!conversation || conversation.messages.length === 0) && firstRunGuide ? (
          firstRunGuide
        ) : !conversation || conversation.messages.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-4 text-text-muted">
            <span className="flex h-12 w-12 items-center justify-center rounded-lg bg-accent-soft text-accent-text">
              <MessageSquareText size={24} aria-hidden="true" />
            </span>
            <p className="text-sm text-text">Ask anything about your documents</p>
            <div className="relative flex flex-wrap items-center justify-center gap-2">
              <button type="button" onClick={onOpenLocalUploadMenu} className={buttonClass("secondary")}>
                <UploadCloud size={16} />
                Upload
              </button>
              {googleDriveEnabled && (
                <button type="button" onClick={onOpenGoogleDrive} className={buttonClass("secondary")}>
                  <Link2 size={16} />
                  Upload Google Drive
                </button>
              )}
              {emptyUploadMenuOpen && (
                <div className={cx(MENU_PANEL, "absolute top-full mt-2 text-left")}>
                  <button
                    type="button"
                    onClick={() => {
                      onCloseEmptyUploadMenu();
                      ingestPanelRef.current?.openFolderPicker();
                    }}
                    className={MENU_ITEM}
                  >
                    <FolderOpen size={16} />
                    Upload folder
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      onCloseEmptyUploadMenu();
                      ingestPanelRef.current?.openFilePicker();
                    }}
                    className={MENU_ITEM}
                  >
                    <FileUp size={16} />
                    Upload files
                  </button>
                </div>
              )}
            </div>
          </div>
        ) : (
          conversation.messages.map((message) => (
            <ChatMessage
              key={message.id}
              role={message.role}
              content={message.content}
              sources={message.sources}
              streaming={message.streaming}
              stopped={message.stopped}
              error={message.error}
            />
          ))
        )}
        {loading && waitingStatus !== null && <WaitingStatus stage={waitingStatus} />}
      </div>

      <div className="px-3 pb-3 sm:px-6 sm:pb-4">
        {/* One card holds the whole composer: the text on top, the controls
            in a row underneath, at every width. The card's border turns
            accent (with a 1 px ring, 2 px in all) while the textarea has focus. */}
        <div className="relative rounded-lg border border-border bg-surface-raised shadow-sm transition-colors duration-150 has-[textarea:focus]:border-accent has-[textarea:focus]:ring-1 has-[textarea:focus]:ring-accent">
          <textarea
            value={input}
            onChange={(e) => onInputChange(e.target.value)}
            onKeyDown={handleKey}
            rows={1}
            placeholder="Ask a question. Shift+Enter for a new line."
            disabled={loading}
            className="block max-h-40 min-h-[2.75rem] w-full resize-none rounded-t-lg bg-transparent px-3.5 pt-3 pb-1 text-sm text-text placeholder:text-text-muted focus:outline-none focus-visible:outline-none disabled:opacity-60"
          />
          <div className="flex items-center gap-1.5 px-2 pb-2">
            <button
              type="button"
              onClick={onToggleIngestMenu}
              title="Ingest into this chat"
              aria-label="Ingest into this chat"
              aria-expanded={ingestMenuOpen}
              className={iconButtonClass()}
            >
              <UploadCloud size={16} />
            </button>
            {ingestMenuOpen && (
              <div className={cx(MENU_PANEL, "absolute bottom-full left-0 mb-2")}>
                <button
                  type="button"
                  onClick={() => {
                    onCloseIngestMenu();
                    ingestPanelRef.current?.openFolderPicker();
                  }}
                  className={MENU_ITEM}
                >
                  <FolderOpen size={16} />
                  Upload folder
                </button>
                <button
                  type="button"
                  onClick={() => {
                    onCloseIngestMenu();
                    ingestPanelRef.current?.openFilePicker();
                  }}
                  className={MENU_ITEM}
                >
                  <FileUp size={16} />
                  Upload files
                </button>
                {googleDriveEnabled && (
                  <div className="border-t border-border pt-1.5">
                    <div className="mb-1 px-2 text-xs font-medium text-text-muted">Google Drive</div>
                    <button type="button" onClick={onOpenGoogleDrive} className={cx(buttonClass("secondary", "sm"), "w-full")}>
                      <Link2 size={14} />
                      Open Google Drive
                    </button>
                  </div>
                )}
              </div>
            )}
            {/* Native select for free keyboard and screen-reader support;
                only its chrome is restyled, with a token-coloured chevron. */}
            <span className="relative inline-flex">
              <select
                value={mode}
                onChange={(e) => onModeChange(e.target.value as QueryMode)}
                disabled={loading}
                title="Retrieval depth: Fast (quick answers), Medium (balanced), High (deep search)"
                className="h-9 cursor-pointer appearance-none rounded-md bg-transparent pr-7 pl-2.5 text-sm text-text-muted transition-colors duration-150 hover:bg-surface-hover hover:text-text disabled:cursor-not-allowed disabled:opacity-50"
              >
                <option value="fast">Fast</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
              </select>
              <ChevronDown size={14} aria-hidden="true" className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 text-text-muted" />
            </span>
            {/* Thinking switch (#291): a button with role="switch" so screen
                readers announce on/off. Locked while an answer streams, like
                the mode, because it applies to the next question. */}
            <button
              type="button"
              role="switch"
              aria-checked={thinking}
              aria-label="Thinking"
              onClick={() => onThinkingChange(!thinking)}
              disabled={loading}
              title={
                thinking
                  ? "Thinking on: the model reasons before answering (slower, can catch more)"
                  : "Thinking off: answers start in seconds"
              }
              className={cx(
                "inline-flex h-9 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-sm transition-colors duration-150 hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-50",
                thinking ? "bg-accent-soft text-accent-text" : "text-text-muted hover:text-text",
              )}
            >
              <Brain size={14} aria-hidden="true" />
              Thinking
            </button>
            {loading ? (
              // Stop keeps whatever text has arrived (#167).
              <button type="button" onClick={onStop} className={cx(buttonClass("secondary"), "ml-auto")}>
                <Square size={14} aria-hidden="true" />
                Stop
              </button>
            ) : (
              <button
                type="button"
                onClick={onSend}
                disabled={input.trim().length === 0}
                className={cx(buttonClass("primary"), "ml-auto")}
              >
                <SendHorizonal size={16} />
                Send
              </button>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
