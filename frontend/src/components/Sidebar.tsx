/**
 * Left rail of the three-pane shell.
 *
 * Purely presentational: app title, theme toggle, dependency `HealthDot`,
 * new-chat / Google Drive actions, the conversation list, the Upcoming /
 * Sources / Settings view switch, and the Knowledge base (wiki + folder
 * watcher) controls. All state lives in the shell's hooks; this component
 * only raises callbacks.
 *
 * Upcoming is only listed when Gmail reminders are enabled on the backend
 * (`upcomingEnabled`, #159): with the default `GMAIL_ENABLED=false` it could
 * only ever say "Connect Gmail in Settings", which distracts from document
 * chat. Layout (static column vs. small-screen drawer) belongs to the shell.
 */
import {
  CalendarClock,
  FolderCog,
  Moon,
  Plus,
  Settings,
  Sparkles,
  Sun,
  Trash2,
  UploadCloud,
} from "lucide-react";
import type { HealthResponse } from "../api/client";
import type { Conversation } from "../conversationState";
import { isDarkTheme } from "../theme";
import { HealthDot } from "./HealthDot";
import { KnowledgeBaseControls } from "./KnowledgeBaseControls";
import type { ThemeMode } from "./SettingsPage";

/** Props for {@link Sidebar}. */
export interface SidebarProps {
  /** Active UI theme. */
  theme: ThemeMode;
  /** Latest backend health probe, or null while checking. */
  health: HealthResponse | null;
  /** All conversations to list. */
  conversations: Conversation[];
  /** Id of the selected conversation. */
  activeId: string;
  /** Which main pane is showing — highlights list items and settings. */
  view: "chat" | "settings" | "sources" | "upcoming";
  /** Whether the Google Drive feature is compiled in. */
  googleDriveEnabled: boolean;
  onToggleTheme: () => void;
  onNewChat: () => void;
  onOpenGoogleDrive: () => void;
  onSelectConversation: (id: string) => void;
  /** Delete one conversation (local + persisted). */
  onDeleteConversation: (id: string) => void;
  onToggleSettings: () => void;
  onToggleSources: () => void;
  onToggleUpcoming: () => void;
  /** Reminders waiting on the user (due + needs review); badge hidden at 0. */
  attentionCount: number;
  /**
   * Whether the backend has Gmail reminders enabled (`GET /gmail/status`
   * answered, connected or not). False hides the Upcoming item entirely.
   */
  upcomingEnabled: boolean;
}

/** Left rail: branding, health, chat list, navigation, Knowledge base controls. */
export function Sidebar({
  theme,
  health,
  conversations,
  activeId,
  view,
  googleDriveEnabled,
  onToggleTheme,
  onNewChat,
  onOpenGoogleDrive,
  onSelectConversation,
  onDeleteConversation,
  onToggleSettings,
  onToggleSources,
  onToggleUpcoming,
  attentionCount,
  upcomingEnabled,
}: SidebarProps) {
  const dark = isDarkTheme(theme);

  return (
    <aside className={dark ? "flex h-full w-72 shrink-0 flex-col border-r border-neutral-800 bg-neutral-900" : "flex h-full w-72 shrink-0 flex-col border-r border-neutral-200 bg-white"}>
      <div className={dark ? "border-b border-neutral-800 px-4 py-3" : "border-b border-neutral-200 px-4 py-3"}>
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Sparkles size={18} className="text-emerald-600" />
            <h1 className={dark ? "text-base font-semibold text-neutral-100" : "text-base font-semibold"}>Personal Copilot</h1>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onToggleTheme}
              aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
              title={dark ? "Switch to light theme" : "Switch to dark theme"}
              className={
                dark
                  ? "rounded-md p-1.5 text-neutral-300 hover:bg-neutral-800 hover:text-neutral-100"
                  : "rounded-md p-1.5 text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
              }
            >
              {dark ? <Sun size={16} /> : <Moon size={16} />}
            </button>
            <HealthDot health={health} />
          </div>
        </div>
        <button
          type="button"
          onClick={onNewChat}
          className="flex w-full items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-800"
        >
          <Plus size={16} />
          New chat
        </button>
        {googleDriveEnabled && (
          <button
            type="button"
            onClick={onOpenGoogleDrive}
            className={
              dark
                ? "mt-2 flex w-full items-center justify-center gap-2 rounded-md border border-neutral-700 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800"
                : "mt-2 flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 hover:bg-neutral-50"
            }
          >
            <UploadCloud size={16} />
            Upload Google Drive
          </button>
        )}
      </div>

      <nav className="min-h-0 flex-1 space-y-1 overflow-y-auto p-3">
        {conversations.map((conversation) => {
          const active = conversation.id === activeId;
          return (
            // A div wrapper (not nested <button>s — invalid HTML) so the
            // row selects on click while the trash icon deletes.
            <div
              key={conversation.id}
              className={
                active && view === "chat"
                  ? "group flex w-full items-start gap-1 rounded-md bg-neutral-900 px-3 py-2 text-left text-sm text-white"
                  : dark
                    ? "group flex w-full items-start gap-1 rounded-md px-3 py-2 text-left text-sm text-neutral-300 hover:bg-neutral-800"
                    : "group flex w-full items-start gap-1 rounded-md px-3 py-2 text-left text-sm text-neutral-700 hover:bg-neutral-100"
              }
            >
              <button
                type="button"
                onClick={() => onSelectConversation(conversation.id)}
                className="min-w-0 flex-1 text-left"
              >
                <div className="truncate">{conversation.title}</div>
                <div
                  className={
                    active && view === "chat"
                      ? "text-[11px] text-neutral-300"
                      : dark
                        ? "text-[11px] text-neutral-500"
                        : "text-[11px] text-neutral-400"
                  }
                >
                  {conversation.messages.length} messages ·{" "}
                  {conversation.artifacts.length} uploads
                </div>
              </button>
              <button
                type="button"
                onClick={() => onDeleteConversation(conversation.id)}
                aria-label={`Delete conversation ${conversation.title}`}
                title="Delete conversation"
                className={
                  active && view === "chat"
                    ? "mt-0.5 rounded p-1 text-neutral-400 opacity-0 hover:text-red-400 focus:opacity-100 group-hover:opacity-100"
                    : dark
                      ? "mt-0.5 rounded p-1 text-neutral-500 opacity-0 hover:text-red-400 focus:opacity-100 group-hover:opacity-100"
                      : "mt-0.5 rounded p-1 text-neutral-400 opacity-0 hover:text-red-500 focus:opacity-100 group-hover:opacity-100"
                }
              >
                <Trash2 size={14} />
              </button>
            </div>
          );
        })}
      </nav>

      <div className={dark ? "border-t border-neutral-800 p-3" : "border-t border-neutral-200 p-3"}>
        {upcomingEnabled && (
          <button
            type="button"
            onClick={onToggleUpcoming}
            // The count goes in the accessible name too, so it isn't a
            // sighted-only signal.
            aria-label={
              attentionCount > 0
                ? `Upcoming, ${attentionCount} need attention`
                : "Upcoming"
            }
            className={
              view === "upcoming"
                ? dark
                  ? "mb-1 flex w-full items-center gap-2 rounded-md bg-neutral-800 px-3 py-2 text-sm font-medium text-neutral-100"
                  : "mb-1 flex w-full items-center gap-2 rounded-md bg-neutral-100 px-3 py-2 text-sm font-medium text-neutral-900"
                : dark
                  ? "mb-1 flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-400 hover:bg-neutral-800 hover:text-neutral-100"
                  : "mb-1 flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
            }
          >
            <CalendarClock size={16} />
            Upcoming
            {attentionCount > 0 && (
              <span className="ml-auto rounded-full bg-emerald-600 px-2 py-0.5 text-[11px] font-medium text-white">
                {attentionCount}
              </span>
            )}
          </button>
        )}
        <button
          type="button"
          onClick={onToggleSources}
          className={
            view === "sources"
              ? dark
                ? "mb-1 flex w-full items-center gap-2 rounded-md bg-neutral-800 px-3 py-2 text-sm font-medium text-neutral-100"
                : "mb-1 flex w-full items-center gap-2 rounded-md bg-neutral-100 px-3 py-2 text-sm font-medium text-neutral-900"
              : dark
                ? "mb-1 flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-400 hover:bg-neutral-800 hover:text-neutral-100"
                : "mb-1 flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
          }
        >
          <FolderCog size={16} />
          Sources
        </button>
        <button
          type="button"
          onClick={onToggleSettings}
          className={
            view === "settings"
              ? dark
                ? "flex w-full items-center gap-2 rounded-md bg-neutral-800 px-3 py-2 text-sm font-medium text-neutral-100"
                : "flex w-full items-center gap-2 rounded-md bg-neutral-100 px-3 py-2 text-sm font-medium text-neutral-900"
              : dark
                ? "flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-400 hover:bg-neutral-800 hover:text-neutral-100"
                : "flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
          }
        >
          <Settings size={16} />
          Settings
        </button>
      </div>
      <div className={dark ? "border-t border-neutral-800 p-3" : "border-t border-neutral-200 p-3"}>
        <KnowledgeBaseControls theme={theme} />
      </div>
    </aside>
  );
}
