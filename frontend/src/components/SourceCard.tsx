/**
 * Citation card for one cited file.
 *
 * Renders a file-type tag and the file's basename on the top row with a
 * five-step relevance meter and the "N% match" text derived from the best
 * passage's cosine similarity, the full relative path underneath in mono, and "N passages" when the answer drew on
 * more than one passage of the file (#157: one card per file, not per
 * chunk). The card is shown under assistant messages by
 * `ChatMessage` so the user can trace every answer back to the
 * specific file it was grounded in.
 *
 * Behaviour switch on `onClick`:
 *
 *   - With `onClick` → renders as a `<button>` for keyboard/a11y
 *     correctness (`cursor-pointer`, hover state, Enter/Space activate).
 *   - Without → renders as a static `<div>` so static citation lists
 *     don't accidentally end up in the tab order.
 */
import type { QuerySource } from "../api/client";
import { RelevanceMeter } from "./ui/Badge";
import { cardClass, cx } from "./ui/styles";

/** Props for {@link SourceCard}. */
interface SourceCardProps {
  /** The source row to render. Only `file_path`, `score` and `passages` are read. */
  source: Pick<QuerySource, "file_path" | "score" | "passages">;
  /**
   * Optional click handler. When provided, the card upgrades to an
   * interactive `<button>` and shows hover affordances.
   */
  onClick?: () => void;
}

/**
 * Return the filename component of a path.
 *
 * Accepts both forward and back slashes for cross-platform paths and
 * tolerates trailing slashes (which would otherwise produce an empty
 * basename).
 */
function basename(path: string): string {
  // Normalise back-slashes to forward and strip any trailing slashes
  // before locating the final separator.
  const stripped = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const idx = stripped.lastIndexOf("/");
  return idx === -1 ? stripped : stripped.slice(idx + 1);
}

/** Short upper-case file-type tag ("MD", "PDF"), or null when there is no extension. */
function extensionTag(name: string): string | null {
  const dot = name.lastIndexOf(".");
  if (dot <= 0 || dot === name.length - 1) return null;
  return name.slice(dot + 1, dot + 5).toUpperCase();
}

/**
 * Render one citation card.
 *
 * Layout: type tag, file name, relevance meter and "N% match" on the top
 * row; the relative path in mono underneath; the passage count last. The
 * accent left edge marks it as evidence for the answer above.
 */
export function SourceCard({ source, onClick }: SourceCardProps) {
  const name = basename(source.file_path);
  const tag = extensionTag(name);
  // Round to whole-percent for human-readable display. Cosine
  // similarity is in [-1, 1] but ingested-corpus scores are
  // overwhelmingly positive, so multiplying by 100 reads naturally.
  const pct =
    typeof source.score === "number"
      ? `${Math.round(source.score * 100)}% match`
      : null;
  // A count of 1 (or a pre-#157 source with no count) says nothing new.
  const passages =
    typeof source.passages === "number" && source.passages > 1
      ? `${source.passages} passages`
      : null;

  const interactive = typeof onClick === "function";
  const className = cx(
    cardClass(interactive),
    "block w-full min-w-0 border-l-[3px] border-l-accent px-3 py-2 text-left",
    interactive ? "cursor-pointer" : "cursor-default",
  );

  // Card body is identical between the two render variants — extract
  // it so we don't duplicate JSX.
  const content = (
    <>
      <div className="flex min-w-0 items-center gap-2">
        {tag && (
          // The extension is already in the name; the tag is a visual cue only.
          <span
            aria-hidden="true"
            className="shrink-0 rounded-sm border border-border bg-surface-sunken px-1 font-mono text-[10px] leading-4 text-text-muted"
          >
            {tag}
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-sm font-medium text-text">{name}</span>
        {typeof source.score === "number" && <RelevanceMeter score={source.score} />}
        {pct && <span className="tabular shrink-0 font-mono text-xs text-text">{pct}</span>}
      </div>
      <div className="mt-0.5 truncate font-mono text-xs text-text-muted">{source.file_path}</div>
      {passages && <div className="mt-0.5 text-xs text-text-muted">{passages}</div>}
    </>
  );

  // `type="button"` is critical — without it the card would default to
  // type="submit" and accidentally fire form submissions when used
  // inside a form (which IngestPanel happens to be).
  if (interactive) {
    return (
      <button type="button" onClick={onClick} className={className}>
        {content}
      </button>
    );
  }
  return <div className={className}>{content}</div>;
}
