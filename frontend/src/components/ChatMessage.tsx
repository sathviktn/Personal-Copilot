/**
 * One message bubble in the chat transcript.
 *
 * Renders one of two shapes depending on `role`:
 *
 *   - `user`     → right-aligned outlined box; content is plain text
 *                  (we trust user input verbatim and preserve line
 *                  breaks via `whitespace-pre-wrap`).
 *   - `assistant` → unboxed text on the page, rendered as Markdown so the
 *                  LLM can use lists, bold, code blocks, etc. When sources
 *                  are attached, a "Grounded in N files" badge heads the
 *                  answer and a grid of `SourceCard`s follows it.
 *
 * A streamed answer (#167) re-renders here on every token under the same
 * React key, so the bubble grows in place; `streaming` marks it
 * `aria-busy` and draws a blinking caret after the last text (CSS
 * `.answer-streaming` in `index.css`), `stopped` adds a "Stopped" note, and `error` shows why a
 * partial answer ended early.
 *
 * Answer text is untrusted: it can quote Markdown from a hostile document.
 * It renders through `SafeMarkdown` (#253), which never produces an image or
 * other fetching element and keeps every link's real destination visible.
 */
import { CircleCheck } from "lucide-react";
import type { QuerySource } from "../api/client";
import { SafeMarkdown } from "./SafeMarkdown";
import { SourceCard } from "./SourceCard";
import { Badge } from "./ui/Badge";
import { cx } from "./ui/styles";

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
  /** Tokens are still arriving: the bubble is marked `aria-busy`. */
  streaming?: boolean;
  /** The user pressed Stop; the text is the partial answer. */
  stopped?: boolean;
  /** Why a partial streamed answer ended early. */
  error?: string;
}

/**
 * One chat message.
 *
 * Width is capped (80% for the user's box, about 72 characters for an
 * answer) so long messages never push the layout out of shape and answers
 * keep a readable line length. Each message fades up once as it is added.
 */
export function ChatMessage({
  role,
  content,
  sources,
  streaming = false,
  stopped = false,
  error,
}: ChatMessageProps) {
  // ---------------- user branch ----------------
  if (role === "user") {
    return (
      <div className="flex animate-message-in justify-end">
        {/* whitespace-pre-wrap preserves the user's line breaks
            (Shift+Enter in App.tsx) without needing markdown. */}
        <div className="max-w-[80%] rounded-lg border border-border bg-surface-raised px-3.5 py-2 text-sm text-text whitespace-pre-wrap">
          {content}
        </div>
      </div>
    );
  }

  // -------------- assistant branch -------------
  const cited = sources && sources.length > 0 ? mergeSourcesByFile(sources) : [];
  return (
    <div className="max-w-[72ch] animate-message-in space-y-2" aria-busy={streaming}>
      {cited.length > 0 && (
        <Badge tone="accent">
          <CircleCheck size={12} aria-hidden="true" />
          Grounded in {cited.length} {cited.length === 1 ? "file" : "files"}
        </Badge>
      )}
      {/* `.prose` is Tailwind's typography plugin; its colours are mapped
          to the theme tokens in index.css. */}
      <div className={cx("prose prose-sm max-w-none text-[15px] leading-relaxed", streaming && "answer-streaming")}>
        <SafeMarkdown>{content}</SafeMarkdown>
      </div>
      {stopped && <p className="text-xs text-text-muted">Stopped</p>}
      {error && (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
      {cited.length > 0 && (
        // One column on phones, two from the `sm` breakpoint up. After the
        // merge each file appears once, so `file_path` is a unique key.
        <div className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-2">
          {cited.map((s) => (
            <SourceCard key={s.file_path} source={s} />
          ))}
        </div>
      )}
    </div>
  );
}
