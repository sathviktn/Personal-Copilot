/**
 * Citation card for one cited file.
 *
 * Renders the file's basename prominently with the full relative path
 * underneath, an optional "N% match" badge derived from the best
 * passage's cosine similarity, and "N passages" when the answer drew on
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
import type { ThemeMode } from "./SettingsPage";

/** Props for {@link SourceCard}. */
interface SourceCardProps {
  /** The source row to render. Only `file_path`, `score` and `passages` are read. */
  source: Pick<QuerySource, "file_path" | "score" | "passages">;
  /**
   * Optional click handler. When provided, the card upgrades to an
   * interactive `<button>` and shows hover affordances.
   */
  onClick?: () => void;
  /** Active app theme. */
  theme?: ThemeMode;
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

/**
 * Render one citation card.
 *
 * Layout: file name + score badge on top row, relative path
 * truncated underneath. Tailwind utility classes keep the styling
 * self-contained — no external CSS module.
 */
export function SourceCard({
  source,
  onClick,
  theme = "light",
}: SourceCardProps) {
  const dark = theme === "dark";
  const name = basename(source.file_path);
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
  // Base style applied to both button and div variants.
  const base = dark
    ? "block w-full rounded-lg border border-neutral-800 bg-neutral-900 px-3 py-2 text-left shadow-sm transition"
    : "block w-full rounded-lg border border-neutral-200 bg-white px-3 py-2 text-left shadow-sm transition";
  // Hover affordances only when the card is actually clickable.
  const hover = interactive
    ? "cursor-pointer hover:border-neutral-400 hover:shadow"
    : "cursor-default";

  // Card body is identical between the two render variants — extract
  // it so we don't duplicate JSX.
  const content = (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className={dark ? "truncate text-sm font-medium text-neutral-100" : "truncate text-sm font-medium text-neutral-900"}>
          {name}
        </span>
        {pct && (
          <span className={dark ? "shrink-0 rounded-full bg-neutral-800 px-2 py-0.5 text-xs text-neutral-400" : "shrink-0 rounded-full bg-neutral-100 px-2 py-0.5 text-xs text-neutral-500"}>
            {pct}
          </span>
        )}
      </div>
      <div className={dark ? "mt-0.5 truncate text-xs text-neutral-400" : "mt-0.5 truncate text-xs text-neutral-500"}>
        {source.file_path}
      </div>
      {passages && (
        <div className={dark ? "mt-0.5 text-xs text-neutral-500" : "mt-0.5 text-xs text-neutral-400"}>
          {passages}
        </div>
      )}
    </>
  );

  // `type="button"` is critical — without it the card would default to
  // type="submit" and accidentally fire form submissions when used
  // inside a form (which IngestPanel happens to be).
  if (interactive) {
    return (
      <button type="button" onClick={onClick} className={`${base} ${hover}`}>
        {content}
      </button>
    );
  }
  return <div className={`${base} ${hover}`}>{content}</div>;
}
