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
  FileUp,
  FolderOpen,
  Link2,
  Loader2,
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
import { isDarkTheme } from "../theme";
import { ChatMessage } from "./ChatMessage";
import type { IngestPanelHandle } from "./IngestPanel";
import type { ThemeMode } from "./SettingsPage";

/**
 * What the transcript announces before the first token (#160, #167).
 * Retrieval runs first and the local model then writes the answer; the
 * stream's `status` events say which, so the label names the step the user
 * can picture instead of a bare "...". Once text streams in, the growing
 * answer itself is the progress indicator and this row disappears.
 */
const WAITING_LABELS: Record<StreamStage, string> = {
  searching: "Searching your documents…",
  answering: "Writing the answer…",
};

/**
 * Light, accessible waiting row shown in place of the assistant's answer.
 *
 * `role="status"` is an implicit polite live region, so screen readers
 * announce the label once without interrupting. The spinner is decorative.
 */
function WaitingStatus({ dark, stage }: { dark: boolean; stage: StreamStage }) {
  return (
    <div
      role="status"
      className={
        dark
          ? "flex items-center gap-2 px-1 text-sm text-neutral-400"
          : "flex items-center gap-2 px-1 text-sm text-neutral-500"
      }
    >
      <Loader2 size={14} className="animate-spin" aria-hidden="true" />
      <span>{WAITING_LABELS[stage]}</span>
    </div>
  );
}

/**
 * Shown instead of the empty state while a saved chat's history is loading,
 * or after loading it failed (#188), so a chat with messages never looks
 * empty. Loading is a polite `status`; failure is an `alert`. Selecting the
 * chat again retries the load.
 */
function HistoryNotice({ dark, failed }: { dark: boolean; failed: boolean }) {
  const tone = dark ? "text-neutral-400" : "text-neutral-500";
  if (failed) {
    return (
      <div role="alert" className={`flex h-full items-center justify-center text-center text-sm ${tone}`}>
        Couldn't load this chat's messages. Select the chat again to retry.
      </div>
    );
  }
  return (
    <div role="status" className={`flex h-full items-center justify-center gap-2 text-sm ${tone}`}>
      <Loader2 size={14} className="animate-spin" aria-hidden="true" />
      <span>Loading messages…</span>
    </div>
  );
}

/** Props for {@link ChatView}. */
export interface ChatViewProps {
  /** The conversation being displayed (undefined only in degenerate state). */
  conversation: Conversation | undefined;
  /** Active UI theme. */
  theme: ThemeMode;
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
  theme,
  loading,
  waitingStatus = "searching",
  input,
  mode,
  scrollRef,
  ingestMenuOpen,
  emptyUploadMenuOpen,
  googleDriveEnabled,
  ingestPanelRef,
  onInputChange,
  onModeChange,
  onSend,
  onStop,
  onToggleIngestMenu,
  onCloseIngestMenu,
  onCloseEmptyUploadMenu,
  onOpenLocalUploadMenu,
  onOpenGoogleDrive,
  firstRunGuide,
}: ChatViewProps) {
  const dark = isDarkTheme(theme);

  function handleKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      onSend();
    }
  }

  return (
    <>
      <div className={dark ? "border-b border-neutral-800 px-6 py-3" : "border-b border-neutral-200 px-6 py-3"}>
        <h2 className={dark ? "truncate text-sm font-semibold text-neutral-100" : "truncate text-sm font-semibold text-neutral-900"}>
          {conversation?.title ?? "New chat"}
        </h2>
        <p className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>
          Searches the shared local knowledge base from all added sources.
        </p>
      </div>

      <div
        ref={scrollRef}
        className="flex-1 space-y-4 overflow-y-auto px-3 py-6 sm:px-6"
      >
        {conversation &&
        needsHydration(conversation) &&
        conversationMessageCount(conversation) > 0 ? (
          <HistoryNotice dark={dark} failed={conversation.loadFailed === true} />
        ) : (!conversation || conversation.messages.length === 0) && firstRunGuide ? (
          firstRunGuide
        ) : !conversation || conversation.messages.length === 0 ? (
          <div className={dark ? "flex h-full flex-col items-center justify-center gap-4 text-neutral-500" : "flex h-full flex-col items-center justify-center gap-4 text-neutral-400"}>
            <MessageSquareText size={36} />
            <p className="text-sm">Ask anything about your documents</p>
            <div className="relative flex flex-wrap items-center justify-center gap-2">
              <button
                type="button"
                onClick={onOpenLocalUploadMenu}
                className={
                  dark
                    ? "flex items-center gap-2 rounded-md border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800"
                    : "flex items-center gap-2 rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 hover:bg-neutral-50"
                }
              >
                <UploadCloud size={16} />
                Upload
              </button>
              {googleDriveEnabled && (
                <button
                  type="button"
                  onClick={onOpenGoogleDrive}
                  className={
                    dark
                      ? "flex items-center gap-2 rounded-md border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800"
                      : "flex items-center gap-2 rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 hover:bg-neutral-50"
                  }
                >
                  <Link2 size={16} />
                  Upload Google Drive
                </button>
              )}
              {emptyUploadMenuOpen && (
                <div className={dark ? "absolute top-full mt-2 w-56 space-y-2 rounded-lg border border-neutral-800 bg-neutral-900 p-2 text-left shadow-lg" : "absolute top-full mt-2 w-56 space-y-2 rounded-lg border border-neutral-200 bg-white p-2 text-left shadow-lg"}>
                  <button
                    type="button"
                    onClick={() => {
                      onCloseEmptyUploadMenu();
                      ingestPanelRef.current?.openFolderPicker();
                    }}
                    className={dark ? "flex w-full items-center gap-2 rounded-md px-2 py-2 text-sm text-neutral-100 hover:bg-neutral-800" : "flex w-full items-center gap-2 rounded-md px-2 py-2 text-sm text-neutral-800 hover:bg-neutral-100"}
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
                    className={dark ? "flex w-full items-center gap-2 rounded-md px-2 py-2 text-sm text-neutral-100 hover:bg-neutral-800" : "flex w-full items-center gap-2 rounded-md px-2 py-2 text-sm text-neutral-800 hover:bg-neutral-100"}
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
              theme={theme}
            />
          ))
        )}
        {loading && waitingStatus !== null && (
          <WaitingStatus dark={dark} stage={waitingStatus} />
        )}
      </div>

      <div className={dark ? "border-t border-neutral-800 bg-neutral-900 px-3 py-3 sm:px-6 sm:py-4" : "border-t border-neutral-200 bg-white px-3 py-3 sm:px-6 sm:py-4"}>
        {/* Phones (#159): the textarea takes its own full-width first line
            (order-first + basis-full) and the controls wrap below it. */}
        <div className="relative flex flex-wrap items-end gap-2 sm:flex-nowrap">
          <button
            type="button"
            onClick={onToggleIngestMenu}
            title="Ingest into this chat"
            aria-label="Ingest into this chat"
            className={
              dark
                ? "inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-neutral-700 bg-neutral-950 text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800"
                : "inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-neutral-300 bg-white text-neutral-700 hover:border-neutral-500 hover:bg-neutral-50"
            }
          >
            <UploadCloud size={17} />
          </button>
          {ingestMenuOpen && (
            <div className={dark ? "absolute bottom-12 left-0 z-10 w-56 space-y-2 rounded-lg border border-neutral-800 bg-neutral-900 p-2 shadow-lg" : "absolute bottom-12 left-0 z-10 w-56 space-y-2 rounded-lg border border-neutral-200 bg-white p-2 shadow-lg"}>
              <button
                type="button"
                onClick={() => {
                  onCloseIngestMenu();
                  ingestPanelRef.current?.openFolderPicker();
                }}
                className={dark ? "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-neutral-100 hover:bg-neutral-800" : "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-neutral-800 hover:bg-neutral-100"}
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
                className={dark ? "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-neutral-100 hover:bg-neutral-800" : "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-neutral-800 hover:bg-neutral-100"}
              >
                <FileUp size={16} />
                Upload files
              </button>
              {googleDriveEnabled && (
                <div className={dark ? "border-t border-neutral-800 pt-2" : "border-t border-neutral-200 pt-2"}>
                  <div className={dark ? "mb-1 text-[11px] font-medium uppercase text-neutral-400" : "mb-1 text-[11px] font-medium uppercase text-neutral-500"}>
                    Google Drive
                  </div>
                  <button
                    type="button"
                    onClick={onOpenGoogleDrive}
                    className={
                      dark
                        ? "flex w-full items-center justify-center gap-2 rounded-md border border-neutral-700 px-2 py-2 text-xs text-neutral-100 hover:border-neutral-500 hover:bg-neutral-800"
                        : "flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 px-2 py-2 text-xs text-neutral-800 hover:border-neutral-500"
                    }
                  >
                    <Link2 size={14} />
                    Open Google Drive
                  </button>
                </div>
              )}
            </div>
          )}
          <textarea
            value={input}
            onChange={(e) => onInputChange(e.target.value)}
            onKeyDown={handleKey}
            rows={1}
            placeholder="Ask a question. Shift+Enter for a new line."
            disabled={loading}
            className={
              dark
                ? "order-first max-h-40 min-h-[2.5rem] min-w-0 flex-1 basis-full resize-none rounded-lg border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-500 focus:outline-none disabled:bg-neutral-900 sm:order-none sm:basis-auto"
                : "order-first max-h-40 min-h-[2.5rem] min-w-0 flex-1 basis-full resize-none rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50 sm:order-none sm:basis-auto"
            }
          />
          <select
            value={mode}
            onChange={(e) => onModeChange(e.target.value as QueryMode)}
            disabled={loading}
            title="Retrieval depth: Fast (quick answers), Medium (balanced), High (deep search)"
            className={
              dark
                ? "h-10 shrink-0 rounded-lg border border-neutral-700 bg-neutral-950 px-2 text-sm text-neutral-100 focus:border-neutral-500 focus:outline-none disabled:bg-neutral-900 disabled:opacity-50"
                : "h-10 shrink-0 rounded-lg border border-neutral-300 bg-white px-2 text-sm text-neutral-700 focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50 disabled:opacity-50"
            }
          >
            <option value="fast">Fast</option>
            <option value="medium">Medium</option>
            <option value="high">High</option>
          </select>
          {loading ? (
            // Stop keeps whatever text has arrived (#167).
            <button
              type="button"
              onClick={onStop}
              className="ml-auto inline-flex h-10 items-center gap-1.5 rounded-lg bg-neutral-900 px-4 text-sm text-white hover:bg-neutral-800 sm:ml-0"
            >
              <Square size={14} aria-hidden="true" />
              Stop
            </button>
          ) : (
            <button
              type="button"
              onClick={onSend}
              disabled={input.trim().length === 0}
              className="ml-auto inline-flex h-10 items-center gap-1.5 rounded-lg bg-neutral-900 px-4 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50 sm:ml-0"
            >
              <SendHorizonal size={16} />
              Send
            </button>
          )}
        </div>
      </div>
    </>
  );
}
