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
  FolderOpen,
  MessageSquareText,
  Plus,
  SendHorizonal,
  Settings,
  Sparkles,
  XCircle,
} from "lucide-react";
import { api, ApiError } from "./api/client";
import type {
  HealthResponse,
  IngestFileResult,
  IngestStatus,
  QueryMode,
  QuerySource,
} from "./api/client";
import { ChatMessage } from "./components/ChatMessage";
import { IngestPanel } from "./components/IngestPanel";
import type { IngestPanelHandle } from "./components/IngestPanel";
import { SettingsPage } from "./components/SettingsPage";
import type { AppSettings } from "./components/SettingsPage";

/** One entry in the chat transcript. */
type Message = {
  /** Stable React key — generated client-side, never round-tripped. */
  id: string;
  /** Who said it. Drives bubble alignment in `ChatMessage`. */
  role: "user" | "assistant";
  /** Message body. Plain text for users, Markdown for the assistant. */
  content: string;
  /** Citations attached to an assistant message. Undefined for users. */
  sources?: QuerySource[];
};

/** UI-side record of a folder ingested from a conversation. */
type ConversationArtifact = {
  id: string;
  folderLabel: string;
  createdAt: string;
  files: IngestFileResult[];
};

/** One local chat conversation. */
type Conversation = {
  id: string;
  title: string;
  messages: Message[];
  artifacts: ConversationArtifact[];
};

/** How often to re-probe `/health`. */
const HEALTH_INTERVAL_MS = 30_000;

const SETTINGS_KEY = "copilot_settings";
const DEFAULT_SETTINGS: AppSettings = { chunkSize: 800, chunkOverlap: 150 };

function loadSettings(): AppSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (raw) return { ...DEFAULT_SETTINGS, ...JSON.parse(raw) };
  } catch { /* ignore corrupt localStorage */ }
  return DEFAULT_SETTINGS;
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
}: {
  artifacts: ConversationArtifact[];
  onIngestComplete: (status: IngestStatus) => void;
  ingestPanelRef: RefObject<IngestPanelHandle | null>;
  chunkSize: number;
  chunkOverlap: number;
}) {
  const totals = useMemo(() => {
    const files = artifacts.flatMap((artifact) => artifact.files);
    return {
      passed: files.filter((file) => file.status === "ingested").length,
      failed: files.filter((file) => file.status === "failed").length,
    };
  }, [artifacts]);

  return (
    <aside className="flex w-86 shrink-0 flex-col border-l border-neutral-200 bg-neutral-50">
      <div className="border-b border-neutral-200 bg-white px-4 py-3">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-neutral-900">Artifacts</h2>
            <p className="text-xs text-neutral-500">
              {totals.passed} ingested · {totals.failed} failed
            </p>
          </div>
          <FileText size={18} className="text-neutral-500" />
        </div>
      </div>

      <div className="border-b border-neutral-200 bg-white p-4">
        <IngestPanel
          ref={ingestPanelRef}
          onIngestComplete={onIngestComplete}
          showButton={false}
          chunkSize={chunkSize}
          chunkOverlap={chunkOverlap}
        />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {artifacts.length === 0 ? (
          <div className="rounded-lg border border-dashed border-neutral-300 bg-white p-4 text-sm text-neutral-500">
            Choose a folder in this chat to see ingested and failed files here.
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
                  className="rounded-lg border border-neutral-200 bg-white p-3"
                >
                  <div className="mb-3">
                    <h3 className="truncate text-sm font-semibold text-neutral-900">
                      {artifact.folderLabel}
                    </h3>
                    <p className="text-xs text-neutral-400">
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
                          className="flex items-start gap-2 rounded-md bg-neutral-50 px-2 py-1.5 text-xs"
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
                            <div className="truncate font-medium text-neutral-800">
                              {basename(file.file_path)}
                            </div>
                            <div
                              className={
                                ok
                                  ? "text-[11px] text-neutral-400"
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
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [view, setView] = useState<"chat" | "settings">("chat");
  const [appSettings, setAppSettings] = useState<AppSettings>(loadSettings);
  const scrollRef = useRef<HTMLDivElement>(null);
  const ingestPanelRef = useRef<IngestPanelHandle | null>(null);

  const activeConversation =
    conversations.find((conversation) => conversation.id === activeId) ??
    conversations[0];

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
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [activeConversation?.messages.length, loading, activeId]);

  function updateActiveConversation(update: (conversation: Conversation) => Conversation) {
    setConversations((prev) =>
      prev.map((conversation) =>
        conversation.id === activeId ? update(conversation) : conversation,
      ),
    );
  }

  function handleNewChat() {
    const next = createConversation(conversations.length + 1);
    setConversations((prev) => [next, ...prev]);
    setActiveId(next.id);
    setInput("");
  }

  async function handleSend() {
    const question = input.trim();
    if (!question || loading || !activeConversation) return;
    const userMsg: Message = {
      id: crypto.randomUUID(),
      role: "user",
      content: question,
    };
    updateActiveConversation((conversation) => ({
      ...conversation,
      title:
        conversation.messages.length === 0
          ? question.slice(0, 42)
          : conversation.title,
      messages: [...conversation.messages, userMsg],
    }));
    setInput("");
    setLoading(true);
    try {
      const res = await api.query({
        question,
        mode,
        ...queryHints(activeConversation),
      });
      updateActiveConversation((conversation) => ({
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
      }));
    } catch (err) {
      const message =
        err instanceof ApiError
          ? `Error: ${err.message}`
          : err instanceof Error
            ? `Error: ${err.message}`
            : "Error: query failed";
      updateActiveConversation((conversation) => ({
        ...conversation,
        messages: [
          ...conversation.messages,
          { id: crypto.randomUUID(), role: "assistant", content: message },
        ],
      }));
    } finally {
      setLoading(false);
    }
  }

  function handleIngestComplete(status: IngestStatus) {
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

  function handleKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  return (
    <div className="flex h-screen w-screen bg-neutral-100 text-neutral-900">
      <aside className="flex w-72 shrink-0 flex-col border-r border-neutral-200 bg-white">
        <div className="border-b border-neutral-200 px-4 py-3">
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sparkles size={18} className="text-emerald-600" />
              <h1 className="text-base font-semibold">Personal Copilot</h1>
            </div>
            <HealthDot health={health} />
          </div>
          <button
            type="button"
            onClick={handleNewChat}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-800"
          >
            <Plus size={16} />
            New chat
          </button>
        </div>

        <nav className="min-h-0 flex-1 space-y-1 overflow-y-auto p-3">
          {conversations.map((conversation) => {
            const active = conversation.id === activeId;
            return (
              <button
                key={conversation.id}
                type="button"
                onClick={() => { setActiveId(conversation.id); setView("chat"); }}
                className={
                  active && view === "chat"
                    ? "w-full rounded-md bg-neutral-900 px-3 py-2 text-left text-sm text-white"
                    : "w-full rounded-md px-3 py-2 text-left text-sm text-neutral-700 hover:bg-neutral-100"
                }
              >
                <div className="truncate">{conversation.title}</div>
                <div
                  className={
                    active && view === "chat"
                      ? "text-[11px] text-neutral-300"
                      : "text-[11px] text-neutral-400"
                  }
                >
                  {conversation.messages.length} messages ·{" "}
                  {conversation.artifacts.length} ingests
                </div>
              </button>
            );
          })}
        </nav>

        <div className="border-t border-neutral-200 p-3">
          <button
            type="button"
            onClick={() => setView(view === "settings" ? "chat" : "settings")}
            className={
              view === "settings"
                ? "flex w-full items-center gap-2 rounded-md bg-neutral-100 px-3 py-2 text-sm font-medium text-neutral-900"
                : "flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
            }
          >
            <Settings size={16} />
            Settings
          </button>
        </div>
      </aside>

      <main className="flex min-w-0 flex-1 flex-col bg-white">
        {view === "settings" && (
          <SettingsPage
            settings={appSettings}
            onSave={handleSaveSettings}
            onClose={() => setView("chat")}
          />
        )}
        {view !== "settings" && <>
        <div className="border-b border-neutral-200 px-6 py-3">
          <h2 className="truncate text-sm font-semibold text-neutral-900">
            {activeConversation?.title ?? "New chat"}
          </h2>
          <p className="text-xs text-neutral-500">
            Searches the shared local knowledge base from all ingested folders.
          </p>
        </div>

        <div
          ref={scrollRef}
          className="flex-1 space-y-4 overflow-y-auto px-6 py-6"
        >
          {!activeConversation || activeConversation.messages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-neutral-400">
              <MessageSquareText size={36} />
              <p className="text-sm">Ask anything about your documents</p>
            </div>
          ) : (
            activeConversation.messages.map((message) => (
              <ChatMessage
                key={message.id}
                role={message.role}
                content={message.content}
                sources={message.sources}
              />
            ))
          )}
          {loading && <ChatMessage role="assistant" content={LOADING_PLACEHOLDER} />}
        </div>

        <div className="border-t border-neutral-200 bg-white px-6 py-4">
          <div className="flex items-end gap-2">
            <button
              type="button"
              onClick={() => ingestPanelRef.current?.openPicker()}
              title="Ingest folder into this chat"
              aria-label="Ingest folder into this chat"
              className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-neutral-300 bg-white text-neutral-700 hover:border-neutral-500 hover:bg-neutral-50"
            >
              <FolderOpen size={17} />
            </button>
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKey}
              rows={1}
              placeholder="Ask a question. Enter sends, Shift+Enter adds a line."
              disabled={loading}
              className="max-h-40 min-h-[2.5rem] flex-1 resize-none rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50"
            />
            <select
              value={mode}
              onChange={(e) => setMode(e.target.value as QueryMode)}
              disabled={loading}
              title="Retrieval depth: Fast (quick answers), Medium (balanced), High (deep search)"
              className="h-10 shrink-0 rounded-lg border border-neutral-300 bg-white px-2 text-sm text-neutral-700 focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50 disabled:opacity-50"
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
        </>}
      </main>

      <ArtifactPanel
        artifacts={activeConversation?.artifacts ?? []}
        onIngestComplete={handleIngestComplete}
        ingestPanelRef={ingestPanelRef}
        chunkSize={appSettings.chunkSize}
        chunkOverlap={appSettings.chunkOverlap}
      />
    </div>
  );
}

export default App;
