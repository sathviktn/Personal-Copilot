/**
 * One message bubble in the chat transcript.
 *
 * Renders one of two shapes depending on `role`:
 *
 *   - `user`     → right-aligned dark bubble; content is plain text
 *                  (we trust user input verbatim and preserve line
 *                  breaks via `whitespace-pre-wrap`).
 *   - `assistant` → left-aligned light bubble with a bot avatar;
 *                  content is rendered as Markdown so the LLM can use
 *                  lists, bold, code blocks, etc. If sources are
 *                  attached, they appear as a responsive grid of
 *                  `SourceCard`s below the bubble.
 *
 * A streamed answer (#167) re-renders here on every token under the same
 * React key, so the bubble grows in place; `streaming` marks it
 * `aria-busy`, `stopped` adds a "Stopped" note, and `error` shows why a
 * partial answer ended early.
 *
 * The Markdown renderer here is deliberately permissive (no custom
 * remark/rehype plugins) — the system prompt constrains the model
 * enough that we don't need a separate sanitisation layer here.
 */
import ReactMarkdown from "react-markdown";
import { Bot } from "lucide-react";
import type { QuerySource } from "../api/client";
import type { ThemeMode } from "./SettingsPage";
import { SourceCard } from "./SourceCard";

/** The citation fields the grid reads. */
type CitedSource = Pick<QuerySource, "file_path" | "score" | "passages">;

/**
 * Merge sources that name the same file into one card.
 *
 * The backend already returns one source per file (#157); this exists for
 * conversations saved before that, which stored one source per chunk.
 * First-seen order is kept (the backend's retrieval order), the best
 * score wins, and passage counts add up (a missing count means one).
 */
function mergeSourcesByFile(sources: CitedSource[]): CitedSource[] {
  const byPath = new Map<string, CitedSource>();
  for (const source of sources) {
    const existing = byPath.get(source.file_path);
    if (!existing) {
      byPath.set(source.file_path, source);
      continue;
    }
    const best =
      (source.score ?? -Infinity) > (existing.score ?? -Infinity) ? source : existing;
    byPath.set(source.file_path, {
      ...best,
      passages: (existing.passages ?? 1) + (source.passages ?? 1),
    });
  }
  return [...byPath.values()];
}

/** Props for {@link ChatMessage}. */
interface ChatMessageProps {
  /** Who said it. Controls layout (left/right) and avatar visibility. */
  role: "user" | "assistant";
  /** Message text. Plain text for users, Markdown for the assistant. */
  content: string;
  /**
   * Citations to render under the assistant message. Ignored for user
   * messages. Empty arrays render no card grid (no empty container).
   */
  sources?: CitedSource[];
  /** Active app theme. */
  theme?: ThemeMode;
  /** Tokens are still arriving: the bubble is marked `aria-busy`. */
  streaming?: boolean;
  /** The user pressed Stop; the text is the partial answer. */
  stopped?: boolean;
  /** Why a partial streamed answer ended early. */
  error?: string;
}

/**
 * One chat bubble.
 *
 * Width is capped at 80% so long messages never push the layout out
 * of shape on wide screens, while short messages still hug their
 * content.
 */
export function ChatMessage({
  role,
  content,
  sources,
  theme = "light",
  streaming = false,
  stopped = false,
  error,
}: ChatMessageProps) {
  const dark = theme === "dark";
  // ---------------- user branch ----------------
  if (role === "user") {
    return (
      <div className="flex justify-end">
        {/* whitespace-pre-wrap preserves the user's line breaks
            (Shift+Enter in App.tsx) without needing markdown. */}
        <div className="max-w-[80%] rounded-2xl rounded-br-sm bg-neutral-900 px-4 py-2 text-sm text-white whitespace-pre-wrap">
          {content}
        </div>
      </div>
    );
  }

  // -------------- assistant branch -------------
  return (
    <div className="flex justify-start gap-2">
      {/* Avatar. `aria-hidden` because the role is conveyed visually +
          by the bubble's left-alignment; a screen reader would double-
          announce otherwise. */}
      <div className={dark ? "mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-neutral-800 text-neutral-300" : "mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-neutral-100 text-neutral-600"}>
        <Bot size={16} aria-hidden="true" />
      </div>
      <div className="max-w-[80%] space-y-2" aria-busy={streaming}>
        {/* `.prose` is Tailwind's typography plugin output — it gives
            paragraphs, lists, code blocks, etc. sensible defaults
            without us writing CSS for each. */}
        <div className={dark ? "prose prose-sm max-w-none rounded-2xl rounded-bl-sm bg-neutral-900 px-4 py-2 text-sm text-neutral-100 prose-headings:text-neutral-100 prose-p:text-neutral-100 prose-strong:text-neutral-100 prose-code:text-neutral-100 prose-li:text-neutral-100" : "prose prose-sm max-w-none rounded-2xl rounded-bl-sm bg-neutral-100 px-4 py-2 text-sm text-neutral-900"}>
          <ReactMarkdown>{content}</ReactMarkdown>
        </div>
        {stopped && (
          <p className={dark ? "px-1 text-xs text-neutral-500" : "px-1 text-xs text-neutral-400"}>
            Stopped
          </p>
        )}
        {error && (
          <p role="alert" className={dark ? "px-1 text-xs text-red-400" : "px-1 text-xs text-red-600"}>
            {error}
          </p>
        )}
        {sources && sources.length > 0 && (
          // One column on phones, two columns from the `sm` breakpoint
          // up. After the merge each file appears once, so `file_path`
          // is a unique key.
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {mergeSourcesByFile(sources).map((s) => (
              <SourceCard key={s.file_path} source={s} theme={theme} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
