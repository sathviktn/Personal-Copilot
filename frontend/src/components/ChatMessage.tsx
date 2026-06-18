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
 * The Markdown renderer here is deliberately permissive (no custom
 * remark/rehype plugins) — the system prompt constrains the model
 * enough that we don't need a separate sanitisation layer here.
 */
import ReactMarkdown from "react-markdown";
import { Bot } from "lucide-react";
import type { QuerySource } from "../api/client";
import type { ThemeMode } from "./SettingsPage";
import { SourceCard } from "./SourceCard";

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
  sources?: Pick<QuerySource, "file_path" | "score">[];
  /** Active app theme. */
  theme?: ThemeMode;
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
      <div className="max-w-[80%] space-y-2">
        {/* `.prose` is Tailwind's typography plugin output — it gives
            paragraphs, lists, code blocks, etc. sensible defaults
            without us writing CSS for each. */}
        <div className={dark ? "prose prose-sm max-w-none rounded-2xl rounded-bl-sm bg-neutral-900 px-4 py-2 text-sm text-neutral-100 prose-headings:text-neutral-100 prose-p:text-neutral-100 prose-strong:text-neutral-100 prose-code:text-neutral-100 prose-li:text-neutral-100" : "prose prose-sm max-w-none rounded-2xl rounded-bl-sm bg-neutral-100 px-4 py-2 text-sm text-neutral-900"}>
          <ReactMarkdown>{content}</ReactMarkdown>
        </div>
        {sources && sources.length > 0 && (
          // One column on phones, two columns from the `sm` breakpoint
          // up. Keying by `file_path + index` because two retrieved
          // chunks can share a file_path.
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {sources.map((s, i) => (
              <SourceCard key={`${s.file_path}-${i}`} source={s} theme={theme} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
