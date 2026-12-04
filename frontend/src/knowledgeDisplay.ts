/**
 * Pure display helpers for the Indexed files view (#183).
 *
 * Kept out of the component (like `reminderDisplay.ts` for Upcoming) so the
 * wording a user reads is pinned by small unit tests: the one-line summary
 * shown in the sidebar and the panel, where a passage sits in its file, and
 * how an indexed time is written.
 */
import type { KnowledgePassage, KnowledgeSummary, KnowledgeWikiState } from "./api/client";

/** How each wiki state reads at the end of the summary line. */
const WIKI_WORDING: Record<KnowledgeWikiState, string> = {
  up_to_date: "wiki up to date",
  stale: "wiki out of date",
  not_compiled: "wiki not compiled",
};

/** `1 file` / `8 files`: a count with its noun, pluralised in English. */
export function countOf(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/**
 * The one-line summary, e.g. "8 files, 46 passages, wiki up to date".
 *
 * An empty knowledge base reads "Nothing indexed yet" rather than "0 files".
 */
export function knowledgeSummaryLine(summary: KnowledgeSummary): string {
  if (summary.files === 0) return "Nothing indexed yet";
  return [
    countOf(summary.files, "file"),
    countOf(summary.passages, "passage"),
    WIKI_WORDING[summary.wiki.state],
  ].join(", ");
}

/**
 * Where a passage sits: "Passage 5 of 46 · page 3".
 *
 * The position comes from the list (chunk numbers are storage detail).
 * Only PDFs have pages and only decks have slides; text formats store page
 * 1 for every passage, which would be noise, so it is left out.
 *
 * Args:
 *   filePath: The document's path; its extension decides page vs slide.
 *   passage: The passage being labelled.
 *   index: 0-based position of the passage in the file.
 *   total: Passages in the whole file.
 */
export function passageLabel(
  filePath: string,
  passage: KnowledgePassage,
  index: number,
  total: number,
): string {
  const position = `Passage ${index + 1} of ${total}`;
  if (/\.pdf$/i.test(filePath)) return `${position} · page ${passage.page_number}`;
  if (/\.pptx$/i.test(filePath)) return `${position} · slide ${passage.page_number}`;
  return position;
}

/**
 * An ISO time as a short local date and time, e.g. "4 Dec 2026, 12:05 pm".
 *
 * `locale` and `timeZone` default to the browser's; tests pass both so the
 * output does not depend on the machine. Unparseable input is returned as is.
 */
export function formatIndexedAt(iso: string, locale?: string, timeZone?: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone,
  }).format(date);
}
