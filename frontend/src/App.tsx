/**
 * Top-level shell for the Personal Copilot UI.
 *
 * Two-pane layout:
 *
 *   - **Sidebar (fixed 320 px)** — app title, health dot, and the
 *     ingest panel. The dot polls `/health` every 30 s so a degraded
 *     Ollama or DB shows up before the user notices a failing query.
 *   - **Main pane (flex)** — scrollable chat transcript on top, pinned
 *     textarea + send button at the bottom. Enter sends; Shift+Enter
 *     inserts a newline.
 *
 * State lives here rather than in a context. The app still has one
 * chat session and no auth, so prop drilling stays trivial.
 */
import { useEffect, useRef, useState } from "react";
import { Sparkles, SendHorizonal, MessageSquareText } from "lucide-react";
import { api, ApiError } from "./api/client";
import type { HealthResponse, QuerySource } from "./api/client";
import { ChatMessage } from "./components/ChatMessage";
import { IngestPanel } from "./components/IngestPanel";
import { Phase2Controls } from "./components/Phase2Controls";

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

/** How often to re-probe `/health`. 30 s balances freshness vs. noise. */
const HEALTH_INTERVAL_MS = 30_000;
/**
 * Content used while waiting for the LLM. Three dots reads as
 * "thinking" without needing a separate skeleton component.
 */
const LOADING_PLACEHOLDER = "...";

/**
 * Coloured dot in the sidebar header indicating dependency health.
 *
 * Colour map: grey (probing), green (all good), amber (one dependency
 * down), red (everything down). The full status hangs off `title` so a
 * hover reveals which dependency is the problem.
 */
function HealthDot({ health }: { health: HealthResponse | null }) {
  const ok = health?.ollama === true && health?.db === true;
  const partial = health !== null && !ok;
  const colour = !health
    ? "bg-neutral-300"
    : ok
      ? "bg-green-500"
      : partial
        ? "bg-amber-500"
        : "bg-red-500";
  const tooltip = !health
    ? "Checking…"
    : `Ollama ${health.ollama ? "✓" : "✗"}  DB ${health.db ? "✓" : "✗"}`;
  return (
    <span
      title={tooltip}
      className={`inline-block h-2.5 w-2.5 rounded-full ${colour}`}
      aria-label={tooltip}
    />
  );
}

/**
 * Root component. Owns chat state, input state, and health-probe
 * lifecycle. Renders the sidebar + main pane shell.
 */
function App() {
  // Chat transcript. New messages append to the tail.
  const [messages, setMessages] = useState<Message[]>([]);
  // Controlled value of the composer textarea.
  const [input, setInput] = useState("");
  // True between user submit and assistant response (or error).
  const [loading, setLoading] = useState(false);
  // Last successful `/health` snapshot, or null while we're probing for
  // the first time.
  const [health, setHealth] = useState<HealthResponse | null>(null);
  // Scroll-container ref so the auto-scroll effect can pin the chat to
  // the bottom on new messages.
  const scrollRef = useRef<HTMLDivElement>(null);

  // Health-probe loop. Runs once on mount + every HEALTH_INTERVAL_MS.
  // The `cancelled` flag guards against setState-after-unmount when
  // the component is torn down mid-fetch.
  useEffect(() => {
    let cancelled = false;
    async function probe() {
      try {
        const h = await api.health();
        if (!cancelled) setHealth(h);
      } catch {
        // Backend unreachable — synthesise an all-red health so the
        // dot flips to red rather than getting stuck on grey.
        if (!cancelled) setHealth({ status: "down", version: "?", ollama: false, db: false });
      }
    }
    probe();
    const id = setInterval(probe, HEALTH_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, []);

  // Auto-scroll to the bottom when the transcript grows or the loading
  // placeholder toggles. Re-runs only on length change so editing an
  // existing message wouldn't yank the user's scroll position.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length, loading]);

  /**
   * Send the composer contents as a query. Appends the user message
   * immediately, calls `/query`, then appends the assistant message
   * (or an inline error message) when the response lands.
   */
  async function handleSend() {
    const question = input.trim();
    if (!question || loading) return;
    const userMsg: Message = {
      id: crypto.randomUUID(),
      role: "user",
      content: question,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setLoading(true);
    try {
      const res = await api.query({ question, top_k: 5 });
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: res.answer,
          sources: res.sources,
        },
      ]);
    } catch (err) {
      const message =
        err instanceof ApiError
          ? `Error: ${err.message}`
          : err instanceof Error
            ? `Error: ${err.message}`
            : "Error: query failed";
      setMessages((prev) => [
        ...prev,
        { id: crypto.randomUUID(), role: "assistant", content: message },
      ]);
    } finally {
      setLoading(false);
    }
  }

  /**
   * Textarea key handler. Enter alone submits; Shift+Enter falls
   * through to the default behaviour (newline insertion).
   */
  function handleKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  return (
    <div className="flex h-screen w-screen bg-neutral-50 text-neutral-900">
      <aside className="flex w-80 shrink-0 flex-col gap-4 border-r border-neutral-200 bg-white p-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Sparkles size={18} className="text-violet-600" />
            <h1 className="text-base font-semibold">Personal Copilot</h1>
          </div>
          <HealthDot health={health} />
        </div>

        <IngestPanel />
        <Phase2Controls />

        <div className="mt-auto text-[11px] text-neutral-400">
          Local-first · Phase 2
        </div>
      </aside>

      <main className="flex min-w-0 flex-1 flex-col">
        <div
          ref={scrollRef}
          className="flex-1 space-y-4 overflow-y-auto px-6 py-6"
        >
          {messages.length === 0 && !loading ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-neutral-400">
              <MessageSquareText size={36} />
              <p className="text-sm">Ask anything about your documents</p>
            </div>
          ) : (
            <>
              {messages.map((m) => (
                <ChatMessage
                  key={m.id}
                  role={m.role}
                  content={m.content}
                  sources={m.sources}
                />
              ))}
              {loading && (
                <ChatMessage role="assistant" content={LOADING_PLACEHOLDER} />
              )}
            </>
          )}
        </div>

        <div className="border-t border-neutral-200 bg-white px-6 py-4">
          <div className="flex items-end gap-2">
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKey}
              rows={1}
              placeholder="Ask a question…  (Enter to send, Shift+Enter for newline)"
              disabled={loading}
              className="max-h-40 min-h-[2.5rem] flex-1 resize-none rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-neutral-500 focus:outline-none disabled:bg-neutral-50"
            />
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
      </main>
    </div>
  );
}

export default App;
