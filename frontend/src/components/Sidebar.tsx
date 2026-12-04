/**
 * Left rail of the three-pane shell.
 *
 * Purely presentational: app title, theme toggle, dependency `HealthDot`,
 * new-chat / Google Drive actions, the conversation list, the Upcoming /
 * Sources / Settings view switch, and the Knowledge base (wiki + folder
 * watcher) controls. All state lives in the shell's hooks; this component
 * only raises callbacks. The one piece of local state is which chat row's
 * "More options" menu is open, which keeps it to one menu at a time.
 *
 * Upcoming is only listed when Gmail reminders are enabled on the backend
 * (`upcomingEnabled`, #159): with the default `GMAIL_ENABLED=false` it could
 * only ever say "Connect Gmail in Settings", which distracts from document
 * chat. Layout (static column vs. small-screen drawer) belongs to the shell.
 *
 * Collapsing (#186): when the shell passes `onToggleCollapsed` (wide screens
 * only, see `useSidebarCollapsed`) the header gets a collapse toggle, and
 * `collapsed` swaps the column for a `w-14` icon rail: expand, New chat, and
 * Upcoming / Sources / Indexed files / Settings with tooltips and the attention badge. The
 * chat list, Drive button, health dot and Knowledge base controls are not
 * rendered on the rail; unmounting `KnowledgeBaseControls` also stops its
 * wiki/watcher status polling, and it fetches fresh status when expanded.
 * The width change is a CSS transition (off under `prefers-reduced-motion`);
 * each layout's content has a fixed width so text never reflows mid-animation.
 *
 * Indexed files (#183): the Knowledge base panel's first button opens the
 * read-only Indexed files view with the one-line summary under it; the rail
 * has the same entry as an icon. `onWikiFinished` is passed through to the
 * panel, which already polls the wiki status.
 *
 * Chat rows (#186): each row has a "More options" `ActionMenu` instead of a
 * bare trash button. It shows on row hover or keyboard focus, stays visible
 * while open, and is always visible below `lg` and on touch screens, where
 * there is no hover.
 */
import { useId, useState } from "react";
import type { ReactNode } from "react";
import {
  CalendarClock,
  Database,
  FolderCog,
  Moon,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  Sparkles,
  Sun,
  Trash2,
  UploadCloud,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { HealthResponse } from "../api/client";
import { conversationMessageCount } from "../conversationState";
import type { Conversation } from "../conversationState";
import { isDarkTheme } from "../theme";
import { ActionMenu } from "./ActionMenu";
import type { ActionMenuItem } from "./ActionMenu";
import { HealthDot } from "./HealthDot";
import { KnowledgeBaseControls } from "./KnowledgeBaseControls";
import type { ThemeMode } from "./SettingsPage";

/** Main-pane views the sidebar can switch to. */
type View = "chat" | "settings" | "sources" | "upcoming" | "knowledge";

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
  view: View;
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
  /** Open or close the read-only Indexed files view (#183). */
  onToggleIndexedFiles: () => void;
  /** One-line knowledge base summary; null while unknown. */
  indexedSummary?: string | null;
  /** A wiki compile finished (seen by the Knowledge base panel's poll). */
  onWikiFinished?: () => void;
  /** Reminders waiting on the user (due + needs review); badge hidden at 0. */
  attentionCount: number;
  /**
   * Whether the backend has Gmail reminders enabled (`GET /gmail/status`
   * answered, connected or not). False hides the Upcoming item entirely.
   */
  upcomingEnabled: boolean;
  /** Render as the slim icon rail (#186). Defaults to the full column. */
  collapsed?: boolean;
  /**
   * Collapse/expand request. The toggle button is only rendered when this is
   * given: the shell omits it below `lg`, where the drawer is always full.
   */
  onToggleCollapsed?: () => void;
}

/** Classes for a full-width view-switch button, highlighted when active. */
function navButtonClass(active: boolean, dark: boolean): string {
  const base = "flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm";
  if (active) {
    return dark
      ? `${base} bg-neutral-800 font-medium text-neutral-100`
      : `${base} bg-neutral-100 font-medium text-neutral-900`;
  }
  return dark
    ? `${base} text-neutral-400 hover:bg-neutral-800 hover:text-neutral-100`
    : `${base} text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900`;
}

/** Classes for a small square icon button (header toggles, rail items). */
function iconButtonClass(active: boolean, dark: boolean, padding = "p-1.5"): string {
  const base = `relative rounded-md ${padding}`;
  if (active) {
    return dark ? `${base} bg-neutral-800 text-neutral-100` : `${base} bg-neutral-100 text-neutral-900`;
  }
  return dark
    ? `${base} text-neutral-300 hover:bg-neutral-800 hover:text-neutral-100`
    : `${base} text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900`;
}

/** Accessible name for Upcoming: the count is spoken, not only painted. */
function upcomingLabel(attentionCount: number): string {
  return attentionCount > 0 ? `Upcoming, ${attentionCount} need attention` : "Upcoming";
}

/** Left rail: branding, health, chat list, navigation, Knowledge base controls. */
export function Sidebar(props: SidebarProps) {
  const { theme, collapsed = false } = props;
  const dark = isDarkTheme(theme);
  const asideId = useId();

  const colours = dark ? "border-neutral-800 bg-neutral-900" : "border-neutral-200 bg-white";
  return (
    <aside
      id={asideId}
      className={`flex h-full shrink-0 flex-col overflow-hidden border-r transition-[width] duration-200 ease-out motion-reduce:transition-none ${collapsed ? "w-14" : "w-72"} ${colours}`}
    >
      {collapsed ? (
        <SidebarRail {...props} dark={dark} asideId={asideId} />
      ) : (
        <SidebarColumn {...props} dark={dark} asideId={asideId} />
      )}
    </aside>
  );
}

/** Props shared by the two layouts: everything plus resolved theme and the aside id. */
type LayoutProps = SidebarProps & { dark: boolean; asideId: string };

/** The full `w-72` column: header, chat list, navigation, Knowledge base. */
function SidebarColumn(props: LayoutProps) {
  const { dark, theme } = props;
  const divider = dark ? "border-neutral-800" : "border-neutral-200";
  return (
    <div className="flex h-full w-72 shrink-0 flex-col">
      <SidebarHeader {...props} />
      <ConversationList {...props} />
      <div className={`border-t p-3 ${divider}`}>
        <div className="space-y-1">
          {props.upcomingEnabled && (
            <button
              type="button"
              onClick={props.onToggleUpcoming}
              aria-label={upcomingLabel(props.attentionCount)}
              aria-current={props.view === "upcoming" ? "page" : undefined}
              className={navButtonClass(props.view === "upcoming", dark)}
            >
              <CalendarClock size={16} />
              Upcoming
              {props.attentionCount > 0 && (
                <span className="ml-auto rounded-full bg-emerald-600 px-2 py-0.5 text-[11px] font-medium text-white">
                  {props.attentionCount}
                </span>
              )}
            </button>
          )}
          <button
            type="button"
            onClick={props.onToggleSources}
            aria-current={props.view === "sources" ? "page" : undefined}
            className={navButtonClass(props.view === "sources", dark)}
          >
            <FolderCog size={16} />
            Sources
          </button>
          <button
            type="button"
            onClick={props.onToggleSettings}
            aria-current={props.view === "settings" ? "page" : undefined}
            className={navButtonClass(props.view === "settings", dark)}
          >
            <Settings size={16} />
            Settings
          </button>
        </div>
      </div>
      <div className={`border-t p-3 ${divider}`}>
        <KnowledgeBaseControls
          theme={theme}
          indexedSummary={props.indexedSummary}
          onOpenIndexedFiles={props.onToggleIndexedFiles}
          indexedFilesActive={props.view === "knowledge"}
          onWikiFinished={props.onWikiFinished}
        />
      </div>
    </div>
  );
}

/** Title row (theme, health, collapse toggle), New chat and Google Drive. */
function SidebarHeader({
  dark,
  asideId,
  health,
  googleDriveEnabled,
  onToggleTheme,
  onNewChat,
  onOpenGoogleDrive,
  onToggleCollapsed,
}: LayoutProps) {
  const themeLabel = dark ? "Switch to light theme" : "Switch to dark theme";
  return (
    <div className={dark ? "border-b border-neutral-800 px-4 py-3" : "border-b border-neutral-200 px-4 py-3"}>
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Sparkles size={18} className="text-emerald-600" />
          <h1 className={dark ? "text-base font-semibold text-neutral-100" : "text-base font-semibold"}>Personal Copilot</h1>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onToggleTheme}
            aria-label={themeLabel}
            title={themeLabel}
            className={iconButtonClass(false, dark)}
          >
            {dark ? <Sun size={16} /> : <Moon size={16} />}
          </button>
          <HealthDot health={health} />
          {onToggleCollapsed && (
            <button
              type="button"
              onClick={onToggleCollapsed}
              aria-label="Collapse sidebar"
              title="Collapse sidebar"
              aria-expanded={true}
              aria-controls={asideId}
              className={iconButtonClass(false, dark)}
            >
              <PanelLeftClose size={16} />
            </button>
          )}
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
  );
}

/** Scrolling chat list; owns which row's menu is open (at most one). */
function ConversationList({
  conversations,
  activeId,
  view,
  dark,
  theme,
  onSelectConversation,
  onDeleteConversation,
}: LayoutProps) {
  const [menuFor, setMenuFor] = useState<string | null>(null);

  return (
    <nav className="min-h-0 flex-1 space-y-1 overflow-y-auto p-3">
      {conversations.map((conversation) => {
        const id = conversation.id;
        // To add Rename or Pin later, add an entry here.
        const actions: ActionMenuItem[] = [
          { label: "Delete", icon: Trash2, danger: true, onSelect: () => onDeleteConversation(id) },
        ];
        return (
          <ConversationRow
            key={id}
            conversation={conversation}
            selected={id === activeId && view === "chat"}
            dark={dark}
            theme={theme}
            actions={actions}
            menuOpen={menuFor === id}
            // Functional update: an outside-click close from one row must
            // not undo the open that a click on another row's button made.
            onMenuOpenChange={(open) => setMenuFor((current) => (open ? id : current === id ? null : current))}
            onSelect={() => onSelectConversation(id)}
          />
        );
      })}
    </nav>
  );
}

/** Props for {@link ConversationRow}. */
interface ConversationRowProps {
  conversation: Conversation;
  /** This row is the open chat (and the chat view is showing). */
  selected: boolean;
  dark: boolean;
  theme: ThemeMode;
  /** Entries of the row's "More options" menu. */
  actions: ActionMenuItem[];
  menuOpen: boolean;
  onMenuOpenChange: (open: boolean) => void;
  onSelect: () => void;
}

/** "1 message" / "4 messages": the count with a singular or plural noun. */
function countLabel(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/** One chat: a select button and its "More options" menu, side by side. */
function ConversationRow({
  conversation,
  selected,
  dark,
  theme,
  actions,
  menuOpen,
  onMenuOpenChange,
  onSelect,
}: ConversationRowProps) {
  const rowColours = selected
    ? "bg-neutral-900 text-white"
    : dark
      ? "text-neutral-300 hover:bg-neutral-800"
      : "text-neutral-700 hover:bg-neutral-100";
  const metaColour = selected ? "text-neutral-300" : dark ? "text-neutral-500" : "text-neutral-400";
  const triggerColours = selected
    ? "text-neutral-300 hover:bg-neutral-700 hover:text-white"
    : dark
      ? "text-neutral-400 hover:bg-neutral-700 hover:text-neutral-100"
      : "text-neutral-500 hover:bg-neutral-200 hover:text-neutral-900";
  // Hidden until the row is hovered or keyboard-focused; always shown while
  // its menu is open, below lg (drawer) and on touch screens (no hover).
  const triggerVisibility =
    "opacity-0 group-hover:opacity-100 group-has-[:focus-visible]:opacity-100 aria-expanded:opacity-100 max-lg:opacity-100 pointer-coarse:opacity-100";

  return (
    // A div wrapper (not nested <button>s — invalid HTML) so the row
    // selects on click while the menu button opens its actions.
    <div className={`group flex w-full items-start gap-1 rounded-md px-3 py-2 text-left text-sm ${rowColours}`}>
      <button type="button" onClick={onSelect} className="min-w-0 flex-1 text-left">
        <div className="truncate">{conversation.title}</div>
        <div className={`text-[11px] ${metaColour}`}>
          {countLabel(conversationMessageCount(conversation), "message")} ·{" "}
          {countLabel(conversation.artifacts.length, "upload")}
        </div>
      </button>
      <ActionMenu
        label={`More options for ${conversation.title}`}
        icon={MoreHorizontal}
        items={actions}
        open={menuOpen}
        onOpenChange={onMenuOpenChange}
        theme={theme}
        triggerClassName={`mt-0.5 rounded p-1 ${triggerColours} ${triggerVisibility}`}
      />
    </div>
  );
}

/** The collapsed `w-14` icon rail: expand, New chat, then the view switch. */
function SidebarRail({
  dark,
  asideId,
  view,
  attentionCount,
  upcomingEnabled,
  onToggleCollapsed,
  onNewChat,
  onToggleUpcoming,
  onToggleSources,
  onToggleSettings,
  onToggleIndexedFiles,
}: LayoutProps) {
  return (
    <div className="flex h-full w-14 shrink-0 flex-col items-center gap-1 py-3">
      <RailButton
        label="Expand sidebar"
        icon={PanelLeftOpen}
        dark={dark}
        onClick={onToggleCollapsed}
        expandedControls={asideId}
      />
      <RailButton label="New chat" icon={Plus} dark={dark} onClick={onNewChat} />
      <div className="flex-1" />
      {upcomingEnabled && (
        <RailButton
          label={upcomingLabel(attentionCount)}
          icon={CalendarClock}
          dark={dark}
          active={view === "upcoming"}
          onClick={onToggleUpcoming}
        >
          {attentionCount > 0 && (
            <span className="absolute -top-1 -right-1 rounded-full bg-emerald-600 px-1.5 text-[10px] font-medium text-white">
              {attentionCount}
            </span>
          )}
        </RailButton>
      )}
      <RailButton label="Sources" icon={FolderCog} dark={dark} active={view === "sources"} onClick={onToggleSources} />
      <RailButton
        label="Indexed files"
        icon={Database}
        dark={dark}
        active={view === "knowledge"}
        onClick={onToggleIndexedFiles}
      />
      <RailButton label="Settings" icon={Settings} dark={dark} active={view === "settings"} onClick={onToggleSettings} />
    </div>
  );
}

/** Props for {@link RailButton}. */
interface RailButtonProps {
  /** Accessible name and tooltip. */
  label: string;
  icon: LucideIcon;
  dark: boolean;
  /** Highlight as the current view (`aria-current="page"`). */
  active?: boolean;
  onClick?: () => void;
  /** For the expand toggle: id of the sidebar it controls (`aria-expanded=false`). */
  expandedControls?: string;
  /** Extra content, e.g. a badge. */
  children?: ReactNode;
}

/** One icon-only rail button with a tooltip. */
function RailButton({ label, icon: Icon, dark, active = false, onClick, expandedControls, children }: RailButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      aria-current={active ? "page" : undefined}
      aria-expanded={expandedControls ? false : undefined}
      aria-controls={expandedControls}
      className={iconButtonClass(active, dark, "p-2")}
    >
      <Icon size={18} />
      {children}
    </button>
  );
}
