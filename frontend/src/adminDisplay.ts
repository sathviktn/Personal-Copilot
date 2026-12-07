/**
 * Pure display helpers for the owner's admin page (#185).
 *
 * Kept apart from the components so the wording that matters most is unit
 * tested on its own: how a failed unlock is explained (404 = the admin API
 * is off, 401 = wrong token, never echoing what was typed), what each
 * destructive action deletes, and why actions are blocked while a job runs.
 * Nothing here fetches or holds state.
 */
import { ApiError } from "./api/client";
import type {
  AdminIndexedFile,
  AdminRemoved,
  AdminStats,
  AdminTrace,
  TraceRound,
  TraceTier,
} from "./api/admin";
import { countOf } from "./knowledgeDisplay";

/**
 * Plain wording for a failed unlock (the `GET /admin/stats` probe).
 *
 * The message never includes the typed token or the raw error text: a 404
 * means the server has the admin API switched off (the route hides itself),
 * a 401 means the token did not match.
 */
export function probeErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 404) {
    return (
      "The admin API is not available on this server. It stays off unless " +
      "ADMIN_API_ENABLED=true and ADMIN_API_TOKEN has 24 or more characters; " +
      "set both and restart the backend."
    );
  }
  if (error instanceof ApiError && error.status === 401) {
    return "That token is not right. Check ADMIN_API_TOKEN on the server and type it again.";
  }
  if (error instanceof ApiError) {
    return `The admin API answered with HTTP ${error.status}. Try again.`;
  }
  return "Could not reach the backend. Is it running?";
}

/** Job names as the page shows them, keyed by `AdminStats.jobs`. */
const JOB_LABELS: Record<string, string> = { ingest: "ingest", wiki: "wiki compile" };

/**
 * Jobs writing data right now: ingest, wiki compile, any source sync.
 *
 * The folder watcher is not listed: it only *starts* ingests, and reset
 * stops it first. Mirrors the backend's `_running_jobs`, which makes
 * `POST /admin/reset` answer 409.
 */
export function runningJobs(stats: AdminStats, sources: { status: string }[]): string[] {
  const running = Object.keys(JOB_LABELS)
    .filter((job) => stats.jobs[job] === "running")
    .map((job) => JOB_LABELS[job]);
  if (sources.some((source) => source.status === "syncing")) running.push("source sync");
  return running;
}

/** Why destructive actions are disabled, or `null` when they are allowed. */
export function actionBlockedReason(running: string[]): string | null {
  if (running.length === 0) return null;
  return `Wait for the ${running.join(" and ")} to finish.`;
}

/** One row of the side-by-side knowledge table. */
export interface IndexedFilePair {
  /** The document path (or the wiki path for a page with no document). */
  key: string;
  raw: AdminIndexedFile | null;
  wiki: AdminIndexedFile | null;
}

/** Prefix the wiki compiler puts in front of the raw path (`wiki_paths.py`). */
const WIKI_PREFIX = "wiki/";

/**
 * Pair each document with its compiled wiki page (`wiki/<path>`).
 *
 * Documents come first in path order; wiki pages with no matching document
 * (the corpus index, or a page whose file was removed) follow on their own.
 */
export function pairIndexedFiles(files: AdminIndexedFile[]): IndexedFilePair[] {
  const raw = files.filter((f) => f.namespace === "raw");
  const wiki = new Map(files.filter((f) => f.namespace === "wiki").map((f) => [f.file_path, f]));
  const rows: IndexedFilePair[] = raw
    .sort((a, b) => a.file_path.localeCompare(b.file_path))
    .map((file) => {
      const page = wiki.get(WIKI_PREFIX + file.file_path) ?? null;
      if (page) wiki.delete(page.file_path);
      return { key: file.file_path, raw: file, wiki: page };
    });
  const orphans = [...wiki.values()].sort((a, b) => a.file_path.localeCompare(b.file_path));
  return [...rows, ...orphans.map((page) => ({ key: page.file_path, raw: null, wiki: page }))];
}

/** Milliseconds as "115 ms" or "2.3 s"; "—" when not measured. */
export function formatMs(ms: number | null): string {
  if (ms === null) return "—";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** A cosine score to two decimals; "—" when the retriever gave none. */
export function formatScore(score: number | null): string {
  return score === null ? "—" : score.toFixed(2);
}

/**
 * Wiki state: not compiled, stale, or up to date.
 *
 * `pages` comes from the index (`/admin/stats` → `files.wiki`), not from
 * `/wiki/status`, whose page count describes only a compile run by this
 * server process and reads 0 after a restart. `stale` is `/wiki/status`'s
 * comparison of newest document against newest wiki page.
 */
export function wikiStateLabel(pages: number, stale: boolean | null | undefined): string {
  if (pages === 0) return "not compiled";
  if (stale === true) return "stale";
  if (stale === false) return "up to date";
  return "compiled (freshness unknown)";
}

/** The page's word for each table a destructive route reports (singular). */
const REMOVED_NOUNS: Record<string, string> = {
  conversations: "conversation",
  messages: "message",
  traces: "trace",
  // The page says "passage" for an indexed chunk, as the app does (#183).
  chunks: "passage",
  sources: "source",
  email_facts: "bill fact",
  reminders: "reminder",
};

/** "Removed 2 conversations, 1 message, 0 traces." from a destructive route's body. */
export function removedSummary(removed: AdminRemoved): string {
  const parts = Object.entries(removed).map(([table, count]) =>
    countOf(count, REMOVED_NOUNS[table] ?? table.replace(/_/g, " ")),
  );
  return `Removed ${parts.join(", ")}.`;
}

/** The tier walk of one trace, one line per tier tried, in order. */
export function tierWalk(trace: Pick<AdminTrace, "tiers">): string[] {
  if (trace.tiers.length === 0) return ["No retrieval (greeting or error before retrieval)"];
  return trace.tiers.map(
    (tier) => `${tier.tier}: ${countOf(tier.passages, "passage")}, ${tier.result}`,
  );
}

/** What a check that led to no search ran into, by verdict. */
const STOPPED_VERDICTS: Record<Exclude<TraceRound["verdict"], "insufficient">, string> = {
  sufficient: "sufficient",
  failed: "check failed",
  timeout: "time cap reached",
};

/** What a check that led to a search did next, from the query's fingerprint. */
function searchOutcome(check: TraceRound): string {
  const query = `${check.search_query_chars}-character query #${check.search_query_hash}`;
  return check.search_timed_out
    ? `${check.verdict}; search again (${query}) stopped at the time cap`
    : `${check.verdict}; searched again (${query}), +${countOf(check.added_passages, "passage")}`;
}

/**
 * The agentic checks of one tier (#171), one line each: the verdict and the
 * search it led to, so the admin page shows why a second search happened (or
 * why it did not). The query shows as its length and hash, never its text
 * (#254); fields a pre-#254 row may still carry are not read.
 */
export function roundLines(tier: TraceTier): string[] {
  return (tier.rounds ?? []).map((check) => {
    const outcome =
      check.search_query_hash != null
        ? searchOutcome(check)
        : check.verdict === "insufficient"
          ? "insufficient; no new query to search"
          : STOPPED_VERDICTS[check.verdict];
    return `Check ${check.round}: ${outcome} · ${formatMs(check.check_ms)}`;
  });
}

/** A destructive admin action, as the Actions section offers it. */
export interface AdminAction {
  id: "conversations" | "index-wiki" | "index-raw" | "index-all" | "reminders" | "reset";
  /** Button label. */
  title: string;
  /** Word the owner types to confirm; names the thing being deleted. */
  confirmWord: string;
  /** What will be deleted, with current counts, and that it is permanent. */
  describe: (stats: AdminStats) => string;
}

/** Sum of a per-namespace count map. */
function total(counts: Record<string, number>): number {
  return Object.values(counts).reduce((sum, n) => sum + n, 0);
}

const PERMANENT = "This cannot be undone.";

/** Every destructive action, least to most destructive. */
export const ACTIONS: AdminAction[] = [
  {
    id: "conversations",
    title: "Clear conversations",
    confirmWord: "conversations",
    describe: (s) =>
      `Deletes every chat (${countOf(s.conversations, "conversation")}, ${countOf(s.messages, "message")}) ` +
      `and every answer trace (${countOf(s.traces, "trace")}). Indexed documents stay. ${PERMANENT}`,
  },
  {
    id: "index-wiki",
    title: "Clear wiki pages",
    confirmWord: "wiki",
    describe: (s) =>
      `Deletes the compiled wiki (${countOf(s.files.wiki ?? 0, "page")}, ` +
      `${countOf(s.chunks.wiki ?? 0, "passage")}); answers fall back to the documents ` +
      `until the wiki is compiled again. ${PERMANENT}`,
  },
  {
    id: "index-raw",
    title: "Clear indexed documents",
    confirmWord: "documents",
    describe: (s) =>
      `Deletes the indexed documents (${countOf(s.files.raw ?? 0, "file")}, ` +
      `${countOf(s.chunks.raw ?? 0, "passage")}). Sources stay listed, so a sync indexes them again. ${PERMANENT}`,
  },
  {
    id: "index-all",
    title: "Clear the whole index",
    confirmWord: "index",
    describe: (s) =>
      `Deletes every indexed passage (${countOf(total(s.chunks), "passage")}, documents and wiki) ` +
      `and forgets every source (${countOf(s.sources, "source")}). ${PERMANENT}`,
  },
  {
    id: "reminders",
    title: "Clear reminders",
    confirmWord: "reminders",
    describe: (s) =>
      `Deletes every bill fact (${countOf(s.email_facts, "fact")}) and reminder ` +
      `(${countOf(s.reminders, "reminder")}) and the Gmail sync cursor; the Gmail ` +
      `connection stays. ${PERMANENT}`,
  },
  {
    id: "reset",
    title: "Reset everything",
    confirmWord: "reset",
    describe: (s) =>
      `Returns the app to empty: ${countOf(s.conversations, "conversation")}, ` +
      `${countOf(s.traces, "trace")}, ${countOf(total(s.chunks), "passage")}, ` +
      `${countOf(s.sources, "source")}, ${countOf(s.reminders, "reminder")}. ` +
      `Settings and connected accounts stay. ${PERMANENT}`,
  },
];
