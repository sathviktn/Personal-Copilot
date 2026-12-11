/**
 * Top-level shell for the Personal Copilot UI.
 *
 * A three-pane assistant layout:
 *
 *   - Left rail (`Sidebar`): new chat button, conversation list, health,
 *     the Upcoming/Sources/Settings view switch and the Knowledge base
 *     controls. Upcoming only appears when the backend has Gmail enabled.
 *   - Center (`ChatView` / `SettingsPage` / `SourcesPanel` /
 *     `UpcomingPanel` / `IndexedFilesPanel`): transcript + composer,
 *     settings, the multi-source dashboard, the bill-reminder panel (#80),
 *     or the read-only Indexed files view (#183).
 *   - Right rail (`ArtifactPanel`): ingest control and artifacts from
 *     folders selected in the active conversation; collapsed to a slim
 *     toggle while the chat has none (`useArtifactPane`).
 *
 * Responsive shell (#159): below `lg` the sidebar becomes a drawer opened
 * from a top bar's menu button, and below `xl` the open Artifacts pane
 * overlays the chat, so the transcript and composer keep the full width
 * at tablet (~800 px) and phone (~390 px) sizes without horizontal scroll.
 * From `lg` up the sidebar can collapse to an icon rail (#186,
 * `useSidebarCollapsed`); the drawer below `lg` always shows it in full.
 *
 * Status strip (design pass): a one-line `StatusBar` runs along the bottom
 * of the whole window, under all three panes, with the local service state,
 * the models in use and the index size, from data the shell already holds.
 *
 * The shell is deliberately thin: feature state lives in the hooks under
 * `src/hooks/` (`useChat`, `useHealth`, `useSettings`, `useGoogleDrive`,
 * `useSources`, `useReminders`, `useToasts`, `useArtifactPane`,
 * `useSidebarCollapsed`, `useKnowledge`) and the panes are
 * presentational components.
 * App only owns cross-cutting UI glue — the view switch, the two
 * upload-menu popovers (which both the chat pane and the Drive flow need
 * to close), and the shared `IngestPanel` imperative handle.
 *
 * Retrieval still searches the shared local pgvector corpus by default,
 * so a new conversation can answer from files ingested in previous
 * conversations. The Indexed files view (`useKnowledge`) is not polled:
 * the shell refreshes it when something changes the index (an upload
 * finishes, a source sync finishes or a source is removed, a wiki compile
 * finishes) and whenever the view is opened.
 *
 * The per-conversation artifact list is a UI memory of
 * what was ingested from that chat, not a hard retrieval boundary. The
 * Sources dashboard is a separate, durable, global concept — connecting a
 * folder there is independent of which chat (if any) is open.
 *
 * First run (#207): while `useFirstRun` says the app has nothing indexed
 * and no chats, the chat pane shows `FirstRunGuide` in place of its empty
 * state. The shell feeds it `/health`, the knowledge summary and the
 * shared `IngestPanel`'s status (mirrored through the Artifacts pane), and
 * its buttons reuse the existing pickers, the Sources view and the
 * composer, so the guide adds no second upload or chat path.
 */
import { useEffect, useRef, useState } from "react";
import { FileText, Menu, Sparkles } from "lucide-react";
import type { IngestStatus } from "./api/client";
import { conversationMessageCount } from "./conversationState";
import { ArtifactPanel } from "./components/ArtifactPanel";
import { ChatView } from "./components/ChatView";
import { FirstRunGuide } from "./components/FirstRunGuide";
import { GoogleDriveModal } from "./components/GoogleDriveModal";
import { IndexedFilesPanel } from "./components/IndexedFilesPanel";
import type { IngestPanelHandle } from "./components/IngestPanel";
import { SettingsPage } from "./components/SettingsPage";
import { Sidebar } from "./components/Sidebar";
import { SourcesPanel } from "./components/SourcesPanel";
import { StatusBar } from "./components/StatusBar";
import { ToastStack } from "./components/ToastStack";
import { UpcomingPanel } from "./components/UpcomingPanel";
import { useArtifactPane } from "./hooks/useArtifactPane";
import { useChat } from "./hooks/useChat";
import { useFirstRun } from "./hooks/useFirstRun";
import { useGmail } from "./hooks/useGmail";
import { useGoogleDrive } from "./hooks/useGoogleDrive";
import { useHealth } from "./hooks/useHealth";
import { useKnowledge } from "./hooks/useKnowledge";
import { useReminders } from "./hooks/useReminders";
import { useSettings } from "./hooks/useSettings";
import { useSidebarCollapsed } from "./hooks/useSidebarCollapsed";
import { useSources } from "./hooks/useSources";
import { useToasts } from "./hooks/useToasts";
import { knowledgeSummaryLine } from "./knowledgeDisplay";

/**
 * Root component. Composes the feature hooks and panes; owns only the
 * view switch, upload-menu popovers, and the shared IngestPanel handle.
 */
function App() {
  const [view, setView] = useState<
    "chat" | "settings" | "sources" | "upcoming" | "knowledge"
  >("chat");
  const [ingestMenuOpen, setIngestMenuOpen] = useState(false);
  const [emptyUploadMenuOpen, setEmptyUploadMenuOpen] = useState(false);
  const ingestPanelRef = useRef<IngestPanelHandle | null>(null);
  // Small-screen sidebar drawer; ignored (always shown) from `lg` up.
  const [navOpen, setNavOpen] = useState(false);
  // Wide-screen icon rail (#186); never collapsed below lg (drawer layout).
  const sidebar = useSidebarCollapsed();

  const health = useHealth();
  // Optional integrations follow the backend's own switches (#256): while a
  // flag is off (or /health has not answered yet) its hooks send nothing.
  const gmailEnabled = health?.features?.gmail === true;
  const driveEnabled = health?.features?.google_drive === true;
  const { settings, saveSettings, toggleTheme } = useSettings();
  const chat = useChat();
  const toasts = useToasts();
  // Read-only "what is indexed" view (#183); `refresh` is stable.
  const knowledge = useKnowledge();
  const sources = useSources(toasts.pushToast, knowledge.refresh);
  // Polls from the shell (not from the panel) so the sidebar badge stays
  // current while the user is in chat.
  const reminders = useReminders(toasts.pushToast, gmailEnabled);
  // The one Gmail instance (#256): Settings → Gmail card reads it too. Here
  // only "is there a status" is used: Upcoming stays hidden until Gmail is
  // on and has answered, keeping the experimental feature out of sight.
  const gmail = useGmail(toasts.pushToast, gmailEnabled);
  const upcomingEnabled = gmail.status !== null;
  // Mirrored from the shared IngestPanel for the first-run guide (#207).
  const [ingestStatus, setIngestStatus] = useState<IngestStatus | null>(null);
  const firstRun = useFirstRun({
    knowledgeLoading: knowledge.loading,
    summary: knowledge.summary,
    knowledgeError: knowledge.error,
    hasChats: chat.conversations.some((c) => conversationMessageCount(c) > 0),
  });
  const artifacts = chat.activeConversation?.artifacts ?? [];
  const artifactPane = useArtifactPane(chat.activeId, artifacts.length);
  const drive = useGoogleDrive(ingestPanelRef, () => {
    // A Drive upload starts from the modal; close any menus behind it and
    // show the pane so its progress is visible.
    setIngestMenuOpen(false);
    setEmptyUploadMenuOpen(false);
    artifactPane.setOpen(true);
  }, driveEnabled);

  // The index isn't polled: if it failed to load (backend or database down),
  // re-read it once health says the database is back, so the first-run
  // guide can see whether anything is indexed.
  const dbUp = health?.db === true;
  const { refresh: refreshKnowledge, error: knowledgeError } = knowledge;
  useEffect(() => {
    if (dbUp && knowledgeError) void refreshKnowledge();
  }, [dbUp, knowledgeError, refreshKnowledge]);

  // Escape closes the drawer: its backdrop covers the menu button, so
  // keyboard users need a way out that isn't a pointer tap.
  useEffect(() => {
    if (!navOpen) return;
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setNavOpen(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navOpen]);

  /** Switch the main view and close the small-screen drawer. */
  function showView(next: typeof view) {
    setView(next);
    setNavOpen(false);
  }

  function handleNewChat() {
    const created = chat.newChat();
    showView("chat");
    if (created) setEmptyUploadMenuOpen(false);
  }

  function handleSelectConversation(id: string) {
    chat.selectConversation(id);
    showView("chat");
  }

  /** Empty-state "Upload" button: toggle the local menu, close other popovers. */
  function openLocalUploadMenu() {
    drive.closeModal();
    setEmptyUploadMenuOpen((open) => !open);
    setIngestMenuOpen(false);
  }

  function handleIngestComplete(status: IngestStatus) {
    setEmptyUploadMenuOpen(false);
    setIngestMenuOpen(false);
    chat.addArtifact(status);
    void knowledge.refresh();
  }

  /** Toggle the Indexed files view; opening it re-reads the index. */
  function toggleIndexedFiles() {
    if (view !== "knowledge") void knowledge.refresh();
    showView(view === "knowledge" ? "chat" : "knowledge");
  }

  return (
    // h-dvh + w-full (not h-screen/w-screen): no overflow from mobile browser
    // chrome or a vertical scrollbar, so the page never scrolls sideways.
    // Column: the three panes in a row, then the status strip under them.
    <div className="flex h-dvh w-full flex-col overflow-hidden bg-surface text-text">
      <div className="flex min-h-0 w-full flex-1">
        {navOpen && (
          // Drawer backdrop (small screens only); clicking it closes the menu.
          <button
            type="button"
            tabIndex={-1}
            aria-label="Close menu"
            onClick={() => setNavOpen(false)}
            className="fixed inset-0 z-30 bg-surface-sunken/70 backdrop-blur-[2px] lg:hidden"
          />
        )}
        <div
          id="app-sidebar"
          className={
            navOpen
              ? "fixed inset-y-0 left-0 z-40 flex animate-drawer-in shadow-overlay lg:static lg:z-auto lg:animate-none lg:shadow-none"
              : "hidden lg:flex"
          }
        >
          <Sidebar
            theme={settings.theme}
            health={health}
            conversations={chat.conversations}
            activeId={chat.activeId}
            view={view}
            googleDriveEnabled={driveEnabled}
            onToggleTheme={toggleTheme}
            onNewChat={handleNewChat}
            onOpenGoogleDrive={drive.openModal}
            googleDrive={driveEnabled ? drive : undefined}
            onSelectConversation={handleSelectConversation}
            onDeleteConversation={(id) => void chat.deleteConversation(id)}
            onToggleSettings={() => showView(view === "settings" ? "chat" : "settings")}
            onToggleSources={() => showView(view === "sources" ? "chat" : "sources")}
            onToggleUpcoming={() => showView(view === "upcoming" ? "chat" : "upcoming")}
            onToggleIndexedFiles={toggleIndexedFiles}
            indexedSummary={knowledge.summary ? knowledgeSummaryLine(knowledge.summary) : null}
            onWikiFinished={() => void knowledge.refresh()}
            attentionCount={
              reminders.groups.due.length + reminders.groups.needsReview.length
            }
            upcomingEnabled={upcomingEnabled}
            collapsed={sidebar.collapsed}
            onToggleCollapsed={sidebar.collapsible ? sidebar.toggle : undefined}
          />
        </div>

        <main className="flex min-w-0 flex-1 flex-col bg-surface">
          <header className="flex items-center gap-2 border-b border-border bg-surface-sunken px-3 py-2 lg:hidden">
            <button
              type="button"
              onClick={() => setNavOpen((open) => !open)}
              aria-label="Open menu"
              aria-expanded={navOpen}
              aria-controls="app-sidebar"
              className="rounded-md p-1.5 text-text-muted transition-colors duration-150 hover:bg-surface-hover hover:text-text"
            >
              <Menu size={18} />
            </button>
            {/* Not a heading: the sidebar's h1 is the page title. */}
            <Sparkles size={16} className="text-accent-text" aria-hidden="true" />
            <span className="-ml-1 text-sm font-semibold tracking-tight">Personal Copilot</span>
            {!artifactPane.open && (
              // Phones have no collapsed rail; this is the way back to the pane.
              <button
                type="button"
                onClick={() => artifactPane.setOpen(true)}
                aria-label="Show artifacts"
                aria-expanded={false}
                className="ml-auto rounded-md p-1.5 text-text-muted transition-colors duration-150 hover:bg-surface-hover hover:text-text md:hidden"
              >
                <FileText size={18} />
              </button>
            )}
          </header>
          {view === "settings" && (
            <SettingsPage
              settings={settings}
              onSave={saveSettings}
              onClose={() => setView("chat")}
              gmail={gmail}
            />
          )}
          {view === "sources" && (
            <SourcesPanel
              sources={sources.sources}
              loading={sources.loading}
              error={sources.error}
              googleDriveEnabled={driveEnabled}
              onAdd={sources.addSource}
              onSync={(id) => void sources.syncSource(id)}
              onDelete={(id) => void sources.deleteSource(id)}
              onClose={() => setView("chat")}
            />
          )}
          {view === "upcoming" && upcomingEnabled && (
            <UpcomingPanel
              groups={reminders.groups}
              loading={reminders.loading}
              error={reminders.error}
              onAct={reminders.act}
              onClose={() => setView("chat")}
            />
          )}
          {view === "knowledge" && (
            <IndexedFilesPanel
              knowledge={knowledge}
              onClose={() => setView("chat")}
            />
          )}
          {/* If Gmail turns off while Upcoming is open, fall back to chat. */}
          {(view === "chat" || (view === "upcoming" && !upcomingEnabled)) && (
            <ChatView
              conversation={chat.activeConversation}
              loading={chat.loading}
              waitingStatus={chat.streamStatus}
              input={chat.input}
              mode={chat.mode}
              thinking={chat.thinking}
              scrollRef={chat.scrollRef}
              ingestMenuOpen={ingestMenuOpen}
              emptyUploadMenuOpen={emptyUploadMenuOpen}
              googleDriveEnabled={driveEnabled}
              ingestPanelRef={ingestPanelRef}
              onInputChange={chat.setInput}
              onModeChange={chat.setMode}
              onThinkingChange={chat.setThinking}
              onSend={chat.sendMessage}
              onStop={chat.stopGeneration}
              onToggleIngestMenu={() => setIngestMenuOpen((open) => !open)}
              onCloseIngestMenu={() => setIngestMenuOpen(false)}
              onCloseEmptyUploadMenu={() => setEmptyUploadMenuOpen(false)}
              onOpenLocalUploadMenu={openLocalUploadMenu}
              onOpenGoogleDrive={drive.openModal}
              firstRunGuide={
                firstRun.visible ? (
                  <FirstRunGuide
                    health={health}
                    indexedFiles={knowledge.summary?.files ?? 0}
                    files={knowledge.files}
                    ingest={ingestStatus}
                    onChooseFolder={() => ingestPanelRef.current?.openFolderPicker()}
                    onChooseFiles={() => ingestPanelRef.current?.openFilePicker()}
                    onAddFolderPath={() => showView("sources")}
                    onUsePrompt={chat.setInput}
                    onDismiss={firstRun.dismiss}
                  />
                ) : undefined
              }
            />
          )}
        </main>

        <ArtifactPanel
          artifacts={artifacts}
          open={artifactPane.open}
          onOpenChange={artifactPane.setOpen}
          onIngestComplete={handleIngestComplete}
          onIngestStatusChange={setIngestStatus}
          ingestPanelRef={ingestPanelRef}
          chunkSize={settings.chunkSize}
          chunkOverlap={settings.chunkOverlap}
        />
        {driveEnabled && (
          <GoogleDriveModal
            open={drive.modalOpen}
            status={drive.status}
            folderId={drive.folderId}
            busy={drive.busy}
            error={drive.error}
            onClose={drive.closeModal}
            onFolderIdChange={drive.setFolderId}
            onConnect={drive.connect}
            onUpload={drive.upload}
            onRefresh={drive.refreshStatus}
          />
        )}
        <ToastStack toasts={toasts.toasts} onDismiss={toasts.dismiss} />
      </div>
      <StatusBar health={health} summary={knowledge.summary} />
    </div>
  );
}

export default App;
