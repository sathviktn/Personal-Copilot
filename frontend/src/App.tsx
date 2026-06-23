/**
 * Top-level shell for the Personal Copilot UI.
 *
 * Phase 1 now uses a three-pane assistant layout:
 *
 *   - Left rail: new chat button, conversation list, dependency health.
 *   - Center: active chat transcript and composer.
 *   - Right rail: active-chat ingest control and artifacts from folders
 *     selected in that conversation.
 *
 * Retrieval still searches the shared local pgvector corpus by default,
 * so a new conversation can answer from files ingested in previous
 * conversations. The per-conversation artifact list is a UI memory of
 * what was ingested from that chat, not a hard retrieval boundary.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import type { RefObject } from "react";
import {
  CheckCircle2,
  FileText,
  FileUp,
  FolderOpen,
  Link2,
  Loader2,
  MessageSquareText,
  Moon,
  Plus,
  SendHorizonal,
  Settings,
  Sparkles,
  Sun,
  UploadCloud,
  XCircle,
} from "lucide-react";
import { api, ApiError } from "./api/client";
import type {
  GoogleDriveStatus,
  HealthResponse,
  IngestStatus,
  QueryMode,
} from "./api/client";
import { ChatMessage } from "./components/ChatMessage";
import { IngestPanel } from "./components/IngestPanel";
import type { IngestPanelHandle } from "./components/IngestPanel";
import { Phase2Controls } from "./components/Phase2Controls";
import { SettingsPage } from "./components/SettingsPage";
import type { AppSettings, ThemeMode } from "./components/SettingsPage";
import { applyConversationUpdate } from "./conversationState";
import type {
  Conversation,
  ConversationArtifact,
  Message,
} from "./conversationState";
import { startSequentialPolling } from "./polling";

/** How often to re-probe `/health`. */
const HEALTH_INTERVAL_MS = 30_000;

const SETTINGS_KEY = "copilot_settings";
const GOOGLE_DRIVE_ENABLED = import.meta.env.VITE_ENABLE_GOOGLE_DRIVE === "true";
const DEFAULT_SETTINGS: AppSettings = {
  chunkSize: 800,
  chunkOverlap: 150,
  theme: "light",
};
const GOOGLE_DRIVE_STATUS_INTERVAL_MS = 30_000;

function loadSettings(): AppSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (raw) return { ...DEFAULT_SETTINGS, ...JSON.parse(raw) };
  } catch {
    /* ignore corrupt localStorage */
  }
  return DEFAULT_SETTINGS;
}

/** Return whether the selected theme uses the darker UI palette. */
function isDarkTheme(theme: ThemeMode): boolean {
  return theme === "dark";
}
/** Assistant placeholder while waiting for `/query`. */
const LOADING_PLACEHOLDER = "...";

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

/** Return the basename for a relative file path. */
function basename(path: string): string {
  const stripped = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const idx = stripped.lastIndexOf("/");
  return idx === -1 ? stripped : stripped.slice(idx + 1);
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

/**
 * Coloured dot in the sidebar header indicating dependency health.
 */
function HealthDot({ health }: { health: HealthResponse | null }) {
  const ok = health?.ollama === true && health?.db === true;
  const partial =
    health !== null && health.status === "ok" && health.ollama !== health.db;
  const colour = !health
    ? "bg-neutral-300"
    : ok
      ? "bg-emerald-500"
      : partial
        ? "bg-amber-500"
        : "bg-red-500";
  const tooltip = !health
    ? "Checking"
    : `Ollama ${health.ollama ? "ok" : "down"} DB ${health.db ? "ok" : "down"}`;
  return (
    <span
      title={tooltip}
      className={`inline-block h-2.5 w-2.5 rounded-full ${colour}`}
      aria-label={tooltip}
    />
  );
}

/** Right-hand artifact rail for the active conversation. */
function ArtifactPanel({
  artifacts,
  onIngestComplete,
  ingestPanelRef,
  chunkSize,
  chunkOverlap,
  theme,
}: {
  artifacts: ConversationArtifact[];
  onIngestComplete: (status: IngestStatus) => void;
  ingestPanelRef: RefObject<IngestPanelHandle | null>;
  chunkSize: number;
  chunkOverlap: number;
  theme: ThemeMode;
}) {
  const dark = isDarkTheme(theme);
  const totals = useMemo(() => {
    const files = artifacts.flatMap((artifact) => artifact.files);
    return {
      passed: files.filter((file) => file.status === "ingested").length,
      failed: files.filter((file) => file.status === "failed").length,
    };
  }, [artifacts]);

  return (
    <aside
      className={
        dark
          ? "flex w-86 shrink-0 flex-col border-l border-neutral-800 bg-neutral-950"
          : "flex w-86 shrink-0 flex-col border-l border-neutral-200 bg-neutral-50"
      }
    >
      <div
        className={
          dark
            ? "border-b border-neutral-800 bg-neutral-900 px-4 py-3"
            : "border-b border-neutral-200 bg-white px-4 py-3"
        }
      >
        <div className="flex items-center justify-between">
          <div>
            <h2
              className={
                dark
                  ? "text-sm font-semibold text-neutral-100"
                  : "text-sm font-semibold text-neutral-900"
              }
            >
              Artifacts
            </h2>
            <p className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>
              {totals.passed} added · {totals.failed} failed
            </p>
          </div>
          <FileText size={18} className={dark ? "text-neutral-400" : "text-neutral-500"} />
        </div>
      </div>

      <div
        className={
          dark
            ? "border-b border-neutral-800 bg-neutral-900 p-4"
            : "border-b border-neutral-200 bg-white p-4"
        }
      >
        <IngestPanel
          ref={ingestPanelRef}
          onIngestComplete={onIngestComplete}
          showButton={false}
          chunkSize={chunkSize}
          chunkOverlap={chunkOverlap}
          theme={theme}
        />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {artifacts.length === 0 ? (
          <div
            className={
              dark
                ? "rounded-lg border border-dashed border-neutral-700 bg-neutral-900 p-4 text-sm text-neutral-400"
                : "rounded-lg border border-dashed border-neutral-300 bg-white p-4 text-sm text-neutral-500"
            }
          >
            Add files in this chat to see successful and failed results here.
          </div>
        ) : (
          <div className="space-y-4">
            {artifacts.map((artifact) => {
              const passed = artifact.files.filter(
                (file) => file.status === "ingested",
              );
              const failed = artifact.files.filter(
                (file) => file.status === "failed",
              );
              return (
                <section
                  key={artifact.id}
                  className={
                    dark
                      ? "rounded-lg border border-neutral-800 bg-neutral-900 p-3"
                      : "rounded-lg border border-neutral-200 bg-white p-3"
                  }
                >
                  <div className="mb-3">
                    <h3
                      className={
                        dark
                          ? "truncate text-sm font-semibold text-neutral-100"
                          : "truncate text-sm font-semibold text-neutral-900"
                      }
                    >
                      {artifact.folderLabel}
                    </h3>
                    <p className={dark ? "text-xs text-neutral-500" : "text-xs text-neutral-400"}>
                      {new Date(artifact.createdAt).toLocaleString()}
                    </p>
                  </div>

                  <div className="space-y-2">
                    {[...passed, ...failed].map((file) => {
                      const ok = file.status === "ingested";
                      const Icon = ok ? CheckCircle2 : XCircle;
                      return (
                        <div
                          key={`${artifact.id}-${file.file_path}`}
                          className={
                            dark
                              ? "flex items-start gap-2 rounded-md bg-neutral-800 px-2 py-1.5 text-xs"
                              : "flex items-start gap-2 rounded-md bg-neutral-50 px-2 py-1.5 text-xs"
                          }
                        >
                          <Icon
                            size={14}
                            className={
                              ok
                                ? "mt-0.5 shrink-0 text-emerald-600"
                                : "mt-0.5 shrink-0 text-red-600"
                            }
                          />
                          <div className="min-w-0 flex-1">
                            <div
                              className={
                                dark
                                  ? "truncate font-medium text-neutral-100"
                                  : "truncate font-medium text-neutral-800"
                              }
                            >
                              {basename(file.file_path)}
                            </div>
                            <div
                              className={
                                ok
                                  ? dark
                                    ? "text-[11px] text-neutral-500"
                                    : "text-[11px] text-neutral-400"
                                  : "truncate text-[11px] text-red-600"
                              }
                            >
                              {ok ? `${file.chunks} chunks` : file.error}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </div>
    </aside>
  );
}

/**
 * Lightweight modal for the Google Drive connect/upload flow.
 *
 * The modal surfaces two states:
 *   - not connected: explain what is missing and let the user start OAuth
 *   - connected: collect a Drive folder ID and start ingestion
 */
function GoogleDriveModal({
  open,
  status,
  folderId,
  busy,
  error,
  onClose,
  onFolderIdChange,
  onConnect,
  onUpload,
  onRefresh,
  theme,
}: {
  open: boolean;
  status: GoogleDriveStatus | null;
  folderId: string;
  busy: "connect" | "upload" | null;
  error: string | null;
  onClose: () => void;
  onFolderIdChange: (value: string) => void;
  onConnect: () => void;
  onUpload: () => void;
  onRefresh: () => void;
  theme: ThemeMode;
}) {
  if (!open) return null;

  const connected = status?.connected === true;
  const dark = isDarkTheme(theme);

  return (
    <div className="fixed inset-0 z-20 flex items-center justify-center bg-neutral-950/35 px-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="google-drive-modal-title"
        className={
          dark
            ? "w-full max-w-md rounded-lg border border-neutral-800 bg-neutral-900 p-5 shadow-xl"
            : "w-full max-w-md rounded-lg border border-neutral-200 bg-white p-5 shadow-xl"
        }
      >
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <h2
              id="google-drive-modal-title"
              className={
                dark
                  ? "text-base font-semibold text-neutral-100"
                  : "text-base font-semibold text-neutral-900"
              }
            >
              Upload Google Drive
            </h2>
            <p className={dark ? "mt-1 text-sm text-neutral-400" : "mt-1 text-sm text-neutral-500"}>
              {connected
                ? "Choose a Google Drive folder ID to add files from Drive."
                : "Connect Google Drive before adding files from Drive."}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className={
              dark
                ? "rounded-md p-1 text-neutral-400 hover:bg-neutral-800"
                : "rounded-md p-1 text-neutral-500 hover:bg-neutral-100"
            }
            aria-label="Close Google Drive dialog"
          >
            <XCircle size={18} />
          </button>
        </div>

        <div className="space-y-3">
          <div
            className={
              dark
                ? "rounded-md border border-neutral-800 bg-neutral-800 px-3 py-2 text-xs text-neutral-300"
                : "rounded-md border border-neutral-200 bg-neutral-50 px-3 py-2 text-xs text-neutral-600"
            }
          >
            <div className="flex items-center justify-between gap-3">
              <span>Connection</span>
              <span className={dark ? "font-medium text-neutral-100" : "font-medium text-neutral-800"}>
                {connected ? "Connected" : "Not connected"}
              </span>
            </div>
            {status?.token_path && (
              <div className={dark ? "mt-1 truncate text-[11px] text-neutral-400" : "mt-1 truncate text-[11px] text-neutral-500"}>
                Token path: {status.token_path}
              </div>
            )}
          </div>

          {!connected ? (
            <div className="space-y-3">
              <p className={dark ? "text-sm text-neutral-300" : "text-sm text-neutral-600"}>
                The OAuth screen opens in a new browser tab. If this fails, the
                backend usually has missing `GOOGLE_CLIENT_ID`,
                `GOOGLE_CLIENT_SECRET`, or `GOOGLE_REDIRECT_URI` values.
              </p>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={onConnect}
                  disabled={busy !== null}
                  className="flex flex-1 items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {busy === "connect" ? (
                    <Loader2 size={15} className="animate-spin" />
                  ) : (
                    <Link2 size={15} />
                  )}
                  Connect Google Drive
                </button>
                <button
                  type="button"
                  onClick={onRefresh}
                  disabled={busy !== null}
                  className={
                    dark
                      ? "rounded-md border border-neutral-700 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                      : "rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
                  }
                >
                  Refresh
                </button>
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <label className={dark ? "block text-sm text-neutral-200" : "block text-sm text-neutral-700"}>
                <span className="mb-1 block">Folder ID</span>
                <input
                  type="text"
                  value={folderId}
                  onChange={(event) => onFolderIdChange(event.target.value)}
                  placeholder="root"
                  className={
                    dark
                      ? "w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 outline-none focus:border-neutral-500"
                      : "w-full rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-800 outline-none focus:border-neutral-500"
                  }
                />
              </label>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={onUpload}
                  disabled={busy !== null}
                  className="flex flex-1 items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {busy === "upload" ? (
                    <Loader2 size={15} className="animate-spin" />
                  ) : (
                    <UploadCloud size={15} />
                  )}
                  Add from Google Drive
                </button>
                <button
                  type="button"
                  onClick={onRefresh}
                  disabled={busy !== null}
                  className={
                    dark
                      ? "rounded-md border border-neutral-700 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                      : "rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
                  }
                >
                  Refresh
                </button>
              </div>
            </div>
          )}

          {error && <p className="text-sm text-red-700">{error}</p>}
        </div>
      </div>
    </div>
  );
}

/**
 * Root component. Owns conversations, chat state, input state, and
 * health-probe lifecycle.
 */
function App() {
  const [conversations, setConversations] = useState<Conversation[]>(() => [
    createConversation(1),
  ]);
  const [activeId, setActiveId] = useState(() => conversations[0]?.id ?? "");
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<QueryMode>("medium");
  const [loading, setLoading] = useState(false);
  const [ingestMenuOpen, setIngestMenuOpen] = useState(false);
  const [emptyUploadMenuOpen, setEmptyUploadMenuOpen] = useState(false);
  const [googleDriveModalOpen, setGoogleDriveModalOpen] = useState(false);
  const [googleDriveFolderId, setGoogleDriveFolderId] = useState("root");
  const [googleDriveStatus, setGoogleDriveStatus] =
    useState<GoogleDriveStatus | null>(null);
  const [googleDriveBusy, setGoogleDriveBusy] = useState<
    "connect" | "upload" | null
  >(null);
  const [googleDriveError, setGoogleDriveError] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [view, setView] = useState<"chat" | "settings">("chat");
  const [appSettings, setAppSettings] = useState<AppSettings>(loadSettings);
  const scrollRef = useRef<HTMLDivElement>(null);
  const ingestPanelRef = useRef<IngestPanelHandle | null>(null);

  const activeConversation =
    conversations.find((conversation) => conversation.id === activeId) ??
    conversations[0];
  const dark = isDarkTheme(appSettings.theme);

  useEffect(() => {
    let cancelled = false;
    async function probe() {
      try {
        const h = await api.health();
        if (!cancelled) setHealth(h);
      } catch {
        if (!cancelled) {
          setHealth({ status: "down", version: "?", ollama: false, db: false });
        }
      }
    }
    probe();
    const id = setInterval(probe, HEALTH_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, []);

  useEffect(() => {
    if (!GOOGLE_DRIVE_ENABLED) return;
    let cancelled = false;
    async function refresh() {
      try {
        const status = await api.googleDriveStatus();
        if (!cancelled) {
          setGoogleDriveStatus(status);
          setGoogleDriveError(null);
        }
      } catch (err) {
        if (!cancelled) {
          setGoogleDriveError(
            err instanceof ApiError
              ? err.message
              : err instanceof Error
                ? err.message
                : "Google Drive status unavailable",
          );
        }
      }
    }
    const stopPolling = startSequentialPolling(
      refresh,
      GOOGLE_DRIVE_STATUS_INTERVAL_MS,
    );
    return () => {
      cancelled = true;
      stopPolling();
    };
  }, []);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [activeConversation?.messages.length, loading, activeId]);

  useEffect(() => {
    document.documentElement.dataset.theme = appSettings.theme;
  }, [appSettings.theme]);

  function updateActiveConversation(
    update: (conversation: Conversation) => Conversation,
    targetId: string = activeId,
  ) {
    setConversations((prev) =>
      applyConversationUpdate(prev, activeId, update, targetId),
    );
  }

  function handleNewChat() {
    if (isEmptyConversation(activeConversation)) {
      setView("chat");
      setInput("");
      return;
    }
    const next = createConversation(conversations.length + 1);
    setConversations((prev) => [next, ...prev]);
    setActiveId(next.id);
    setView("chat");
    setInput("");
    setEmptyUploadMenuOpen(false);
  }

  async function refreshGoogleDriveStatus() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    try {
      const status = await api.googleDriveStatus();
      setGoogleDriveStatus(status);
      setGoogleDriveError(null);
    } catch (err) {
      setGoogleDriveError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Google Drive status unavailable",
      );
    }
  }

  async function handleGoogleDriveIngest() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    const folderId = googleDriveFolderId.trim() || "root";
    setGoogleDriveBusy("upload");
    setGoogleDriveError(null);
    setIngestMenuOpen(false);
    setEmptyUploadMenuOpen(false);
    try {
      await ingestPanelRef.current?.ingestGoogleDrive(folderId);
      setGoogleDriveModalOpen(false);
    } catch (err) {
      setGoogleDriveError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Google Drive upload failed",
      );
    } finally {
      setGoogleDriveBusy(null);
    }
  }

  async function handleGoogleDriveConnect() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    const popup = window.open("about:blank", "_blank", "noopener,noreferrer");
    if (!popup) {
      setGoogleDriveError("Popup blocker blocked the connection window.");
      return;
    }
    setGoogleDriveBusy("connect");
    setGoogleDriveError(null);
    try {
      const { authorization_url } = await api.googleDriveAuthUrl();
      popup.location.href = authorization_url;
    } catch (err) {
      popup.close();
      setGoogleDriveError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Google Drive connection failed",
      );
    } finally {
      setGoogleDriveBusy(null);
    }
  }

  async function openGoogleDriveModal() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    setGoogleDriveModalOpen(true);
    await refreshGoogleDriveStatus();
  }

  function openLocalUploadMenu() {
    setGoogleDriveModalOpen(false);
    setEmptyUploadMenuOpen((open) => !open);
    setIngestMenuOpen(false);
  }

  async function handleSend() {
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

  function handleIngestComplete(status: IngestStatus) {
    setEmptyUploadMenuOpen(false);
    setIngestMenuOpen(false);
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

  function handleSaveSettings(next: AppSettings) {
    setAppSettings(next);
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  }

  function handleToggleTheme() {
    handleSaveSettings({
      ...appSettings,
      theme: dark ? "light" : "dark",
    });
  }

  function handleKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  return (
    <div className={dark ? "flex h-screen w-screen bg-neutral-950 text-neutral-100" : "flex h-screen w-screen bg-neutral-100 text-neutral-900"}>
      <aside className={dark ? "flex w-72 shrink-0 flex-col border-r border-neutral-800 bg-neutral-900" : "flex w-72 shrink-0 flex-col border-r border-neutral-200 bg-white"}>
        <div className={dark ? "border-b border-neutral-800 px-4 py-3" : "border-b border-neutral-200 px-4 py-3"}>
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sparkles size={18} className="text-emerald-600" />
              <h1 className={dark ? "text-base font-semibold text-neutral-100" : "text-base font-semibold"}>Personal Copilot</h1>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleToggleTheme}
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
            onClick={handleNewChat}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-800"
          >
            <Plus size={16} />
            New chat
          </button>
          {GOOGLE_DRIVE_ENABLED && (
            <button
              type="button"
              onClick={openGoogleDriveModal}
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
              <button
                key={conversation.id}
                type="button"
                onClick={() => {
                  setActiveId(conversation.id);
                  setView("chat");
                }}
                className={
                  active && view === "chat"
                    ? "w-full rounded-md bg-neutral-900 px-3 py-2 text-left text-sm text-white"
                    : dark
                      ? "w-full rounded-md px-3 py-2 text-left text-sm text-neutral-300 hover:bg-neutral-800"
                      : "w-full rounded-md px-3 py-2 text-left text-sm text-neutral-700 hover:bg-neutral-100"
                }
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
            );
          })}
        </nav>

        <div className={dark ? "border-t border-neutral-800 p-3" : "border-t border-neutral-200 p-3"}>
          <button
            type="button"
            onClick={() => setView(view === "settings" ? "chat" : "settings")}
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
          <Phase2Controls theme={appSettings.theme} />
        </div>
      </aside>

      <main className={dark ? "flex min-w-0 flex-1 flex-col bg-neutral-950" : "flex min-w-0 flex-1 flex-col bg-white"}>
        {view === "settings" && (
          <SettingsPage
            settings={appSettings}
            onSave={handleSaveSettings}
            onClose={() => setView("chat")}
          />
        )}
        {view !== "settings" && (
          <>
            <div className={dark ? "border-b border-neutral-800 px-6 py-3" : "border-b border-neutral-200 px-6 py-3"}>
              <h2 className={dark ? "truncate text-sm font-semibold text-neutral-100" : "truncate text-sm font-semibold text-neutral-900"}>
                {activeConversation?.title ?? "New chat"}
              </h2>
              <p className={dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500"}>
                Searches the shared local knowledge base from all added sources.
              </p>
            </div>

            <div
              ref={scrollRef}
              className="flex-1 space-y-4 overflow-y-auto px-6 py-6"
            >
              {!activeConversation ||
              activeConversation.messages.length === 0 ? (
                <div className={dark ? "flex h-full flex-col items-center justify-center gap-4 text-neutral-500" : "flex h-full flex-col items-center justify-center gap-4 text-neutral-400"}>
                  <MessageSquareText size={36} />
                  <p className="text-sm">Ask anything about your documents</p>
                  <div className="relative flex flex-wrap items-center justify-center gap-2">
                    <button
                      type="button"
                      onClick={openLocalUploadMenu}
                      className={
                        dark
                          ? "flex items-center gap-2 rounded-md border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800"
                          : "flex items-center gap-2 rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 hover:bg-neutral-50"
                      }
                    >
                      <UploadCloud size={16} />
                      Upload
                    </button>
                    {GOOGLE_DRIVE_ENABLED && (
                      <button
                        type="button"
                        onClick={openGoogleDriveModal}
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
                            setEmptyUploadMenuOpen(false);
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
                            setEmptyUploadMenuOpen(false);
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
                activeConversation.messages.map((message) => (
                  <ChatMessage
                    key={message.id}
                    role={message.role}
                    content={message.content}
                    sources={message.sources}
                    theme={appSettings.theme}
                  />
                ))
              )}
              {loading && (
                <ChatMessage
                  role="assistant"
                  content={LOADING_PLACEHOLDER}
                  theme={appSettings.theme}
                />
              )}
            </div>

            <div className={dark ? "border-t border-neutral-800 bg-neutral-900 px-6 py-4" : "border-t border-neutral-200 bg-white px-6 py-4"}>
              <div className="relative flex items-end gap-2">
                <button
                  type="button"
                  onClick={() => setIngestMenuOpen((open) => !open)}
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
                        setIngestMenuOpen(false);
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
                        setIngestMenuOpen(false);
                        ingestPanelRef.current?.openFilePicker();
                      }}
                      className={dark ? "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-neutral-100 hover:bg-neutral-800" : "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-neutral-800 hover:bg-neutral-100"}
                    >
                      <FileUp size={16} />
                      Upload files
                    </button>
                    {GOOGLE_DRIVE_ENABLED && (
                      <div className={dark ? "border-t border-neutral-800 pt-2" : "border-t border-neutral-200 pt-2"}>
                        <div className={dark ? "mb-1 text-[11px] font-medium uppercase text-neutral-400" : "mb-1 text-[11px] font-medium uppercase text-neutral-500"}>
                          Google Drive
                        </div>
                        <button
                          type="button"
                          onClick={openGoogleDriveModal}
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
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleKey}
                  rows={1}
                  placeholder="Ask a question. Enter sends, Shift+Enter adds a line."
                  disabled={loading}
                  className={
                    dark
                      ? "max-h-40 min-h-[2.5rem] flex-1 resize-none rounded-lg border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-500 focus:outline-none disabled:bg-neutral-900"
                      : "max-h-40 min-h-[2.5rem] flex-1 resize-none rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50"
                  }
                />
                <select
                  value={mode}
                  onChange={(e) => setMode(e.target.value as QueryMode)}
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
                <button
                  type="button"
                  onClick={handleSend}
                  disabled={loading || input.trim().length === 0}
                  className="inline-flex h-10 items-center gap-1.5 rounded-lg bg-neutral-900 px-4 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <SendHorizonal size={16} />
                  Send
                </button>
              </div>
            </div>
          </>
        )}
      </main>

      <ArtifactPanel
        artifacts={activeConversation?.artifacts ?? []}
        onIngestComplete={handleIngestComplete}
        ingestPanelRef={ingestPanelRef}
        chunkSize={appSettings.chunkSize}
        chunkOverlap={appSettings.chunkOverlap}
        theme={appSettings.theme}
      />
      {GOOGLE_DRIVE_ENABLED && (
        <GoogleDriveModal
          open={googleDriveModalOpen}
          status={googleDriveStatus}
          folderId={googleDriveFolderId}
          busy={googleDriveBusy}
          error={googleDriveError}
          onClose={() => setGoogleDriveModalOpen(false)}
          onFolderIdChange={setGoogleDriveFolderId}
          onConnect={handleGoogleDriveConnect}
          onUpload={handleGoogleDriveIngest}
          onRefresh={refreshGoogleDriveStatus}
          theme={appSettings.theme}
        />
      )}
    </div>
  );
}

export default App;
