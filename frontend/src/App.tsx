/**
 * Top-level shell for the Personal Copilot UI.
 *
 * Phase 1 now uses a three-pane assistant layout:
 *
 *   - Left rail (`Sidebar`): new chat button, conversation list, health.
 *   - Center (`ChatView` / `SettingsPage`): transcript + composer, or
 *     settings.
 *   - Right rail (`ArtifactPanel`): ingest control and artifacts from
 *     folders selected in the active conversation.
 *
 * The shell is deliberately thin: feature state lives in the hooks under
 * `src/hooks/` (`useChat`, `useHealth`, `useSettings`, `useGoogleDrive`) and
 * the panes are presentational components. App only owns cross-cutting UI
 * glue — the chat/settings view switch, the two upload-menu popovers (which
 * both the chat pane and the Drive flow need to close), and the shared
 * `IngestPanel` imperative handle.
 *
 * Retrieval still searches the shared local pgvector corpus by default,
 * so a new conversation can answer from files ingested in previous
 * conversations. The per-conversation artifact list is a UI memory of
 * what was ingested from that chat, not a hard retrieval boundary.
 */
import { useRef, useState } from "react";
import type { IngestStatus } from "./api/client";
import { ArtifactPanel } from "./components/ArtifactPanel";
import { ChatView } from "./components/ChatView";
import { GoogleDriveModal } from "./components/GoogleDriveModal";
import type { IngestPanelHandle } from "./components/IngestPanel";
import { SettingsPage } from "./components/SettingsPage";
import { Sidebar } from "./components/Sidebar";
import { useChat } from "./hooks/useChat";
import { GOOGLE_DRIVE_ENABLED, useGoogleDrive } from "./hooks/useGoogleDrive";
import { useHealth } from "./hooks/useHealth";
import { useSettings } from "./hooks/useSettings";

/**
 * Root component. Composes the feature hooks and panes; owns only the
 * view switch, upload-menu popovers, and the shared IngestPanel handle.
 */
function App() {
  const [view, setView] = useState<"chat" | "settings">("chat");
  const [ingestMenuOpen, setIngestMenuOpen] = useState(false);
  const [emptyUploadMenuOpen, setEmptyUploadMenuOpen] = useState(false);
  const ingestPanelRef = useRef<IngestPanelHandle | null>(null);

  const health = useHealth();
  const { settings, dark, saveSettings, toggleTheme } = useSettings();
  const chat = useChat();
  const drive = useGoogleDrive(ingestPanelRef, () => {
    // A Drive upload starts from the modal; close any menus behind it.
    setIngestMenuOpen(false);
    setEmptyUploadMenuOpen(false);
  });

  function handleNewChat() {
    const created = chat.newChat();
    setView("chat");
    if (created) setEmptyUploadMenuOpen(false);
  }

  function handleSelectConversation(id: string) {
    chat.selectConversation(id);
    setView("chat");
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
  }

  return (
    <div className={dark ? "flex h-screen w-screen bg-neutral-950 text-neutral-100" : "flex h-screen w-screen bg-neutral-100 text-neutral-900"}>
      <Sidebar
        theme={settings.theme}
        health={health}
        conversations={chat.conversations}
        activeId={chat.activeId}
        view={view}
        googleDriveEnabled={GOOGLE_DRIVE_ENABLED}
        onToggleTheme={toggleTheme}
        onNewChat={handleNewChat}
        onOpenGoogleDrive={drive.openModal}
        onSelectConversation={handleSelectConversation}
        onDeleteConversation={(id) => void chat.deleteConversation(id)}
        onToggleSettings={() => setView(view === "settings" ? "chat" : "settings")}
      />

      <main className={dark ? "flex min-w-0 flex-1 flex-col bg-neutral-950" : "flex min-w-0 flex-1 flex-col bg-white"}>
        {view === "settings" && (
          <SettingsPage
            settings={settings}
            onSave={saveSettings}
            onClose={() => setView("chat")}
          />
        )}
        {view !== "settings" && (
          <ChatView
            conversation={chat.activeConversation}
            theme={settings.theme}
            loading={chat.loading}
            input={chat.input}
            mode={chat.mode}
            scrollRef={chat.scrollRef}
            ingestMenuOpen={ingestMenuOpen}
            emptyUploadMenuOpen={emptyUploadMenuOpen}
            googleDriveEnabled={GOOGLE_DRIVE_ENABLED}
            ingestPanelRef={ingestPanelRef}
            onInputChange={chat.setInput}
            onModeChange={chat.setMode}
            onSend={chat.sendMessage}
            onToggleIngestMenu={() => setIngestMenuOpen((open) => !open)}
            onCloseIngestMenu={() => setIngestMenuOpen(false)}
            onCloseEmptyUploadMenu={() => setEmptyUploadMenuOpen(false)}
            onOpenLocalUploadMenu={openLocalUploadMenu}
            onOpenGoogleDrive={drive.openModal}
          />
        )}
      </main>

      <ArtifactPanel
        artifacts={chat.activeConversation?.artifacts ?? []}
        onIngestComplete={handleIngestComplete}
        ingestPanelRef={ingestPanelRef}
        chunkSize={settings.chunkSize}
        chunkOverlap={settings.chunkOverlap}
        theme={settings.theme}
      />
      {GOOGLE_DRIVE_ENABLED && (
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
          theme={settings.theme}
        />
      )}
    </div>
  );
}

export default App;
