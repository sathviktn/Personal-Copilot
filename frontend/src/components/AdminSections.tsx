/**
 * Read-only sections of the owner's admin page (#185): Overview,
 * Conversations, Knowledge base, Sources and Traces.
 *
 * Each section reads its own routes through `useAdminQuery` when it is
 * shown, so opening one never loads the others, and every failure goes
 * through the page's `describeError` (which re-locks on 401/404).
 *
 * Layout follows the Indexed files view (#183): list first, then one item
 * in place of the list with a back button, so it works at 800 px and
 * 375 px with no horizontal page scroll. Paths wrap (`break-all`), text
 * keeps its line breaks, and the one wide table (a trace's passages) sits
 * in its own horizontally scrollable box. Nothing here edits data.
 *
 * Styling uses theme tokens only (`ui/styles` recipes): no `dark` branching.
 * Counts, ids, paths and timings are `font-mono tabular`.
 */
import { ArrowLeft, Check } from "lucide-react";
import { useCallback, useState } from "react";
import type { ReactNode } from "react";
import type { AdminApi, AdminChunk, AdminConfig, AdminNamespace, AdminStats } from "../api/admin";
import type { SourceSummary, WikiStatus } from "../api/client";
import { formatMs, formatScore, pairIndexedFiles, roundLines, tierWalk, wikiStateLabel } from "../adminDisplay";
import type { IndexedFilePair } from "../adminDisplay";
import { useAdminQuery } from "../hooks/useAdminQuery";
import { countOf, formatIndexedAt } from "../knowledgeDisplay";
import { buttonClass, cardClass, cx, skeletonClass } from "./ui/styles";

/** Props every data-reading section takes. */
interface SectionProps {
  admin: AdminApi;
  describeError: (error: unknown) => string;
}

/** Muted secondary text (the lightest text token that passes AA). */
const MUTED = "text-text-muted";

/** Bordered card on the raised surface. */
const CARD = cx(cardClass(), "p-3");

/** A list row that opens something. */
const ROW_BUTTON = cx(cardClass(true), "w-full px-3 py-2 text-left");

/** Small outlined button (back, load more, open trace). */
const SMALL_BUTTON = buttonClass("secondary", "sm");

/** Loading line and error line shared by every section. */
function QueryState({ loading, error }: { loading: boolean; error: string | null }) {
  return (
    <>
      {loading && (
        <div className="space-y-2 py-2">
          {/* The status line keeps its text (tests and screen readers read it);
              the skeleton lines below are decoration only. */}
          <p role="status" className={`text-sm ${MUTED}`}>
            Loading…
          </p>
          <div className={cx(skeletonClass(), "h-3 w-2/3")} aria-hidden="true" />
          <div className={cx(skeletonClass(), "h-3 w-1/2")} aria-hidden="true" />
        </div>
      )}
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
    </>
  );
}

/** "← back" button above an opened item. */
function BackButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className={SMALL_BUTTON}>
      <ArrowLeft size={14} aria-hidden="true" />
      {label}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Overview
// ---------------------------------------------------------------------------

/** Props for {@link OverviewSection}. */
export interface OverviewProps extends SectionProps {
  stats: AdminStats;
  wiki: WikiStatus | null;
}

/** Sum of a per-namespace count map. */
function sum(counts: Record<string, number>): number {
  return Object.values(counts).reduce((total, n) => total + n, 0);
}

/** Counts, wiki freshness, models in use and job states. */
export function OverviewSection({ admin, describeError, stats, wiki }: OverviewProps) {
  const loadConfig = useCallback(() => admin.config(), [admin]);
  const config = useAdminQuery<AdminConfig>(loadConfig, describeError);
  const [showAll, setShowAll] = useState(false);
  const tiles: [string, number][] = [
    ["Documents", stats.files.raw ?? 0],
    ["Wiki pages", stats.files.wiki ?? 0],
    ["Passages", sum(stats.chunks)],
    ["Chats", stats.conversations],
    ["Messages", stats.messages],
    ["Traces", stats.traces],
    ["Sources", stats.sources],
    ["Reminders", stats.reminders],
  ];
  const setting = (name: string) => String(config.data?.[name] ?? "—");
  return (
    <section aria-label="Overview" className="space-y-4">
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {tiles.map(([label, value]) => (
          <div key={label} className={CARD}>
            <dt className={`text-xs font-medium ${MUTED}`}>{label}</dt>
            <dd className="font-mono text-xl font-semibold tabular">{value}</dd>
          </div>
        ))}
      </dl>
      <dl className={`${CARD} grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm`}>
        <dt className={MUTED}>Wiki</dt>
        <dd>{wikiStateLabel(stats.files.wiki ?? 0, wiki?.stale)}</dd>
        <dt className={MUTED}>Chat model</dt>
        <dd className="font-mono break-all">{setting("llm_model")}</dd>
        <dt className={MUTED}>Embedding model</dt>
        <dd className="font-mono break-all">{setting("embed_model")}</dd>
        <dt className={MUTED}>Jobs</dt>
        <dd>
          {Object.entries(stats.jobs)
            .map(([job, state]) => `${job} ${state}`)
            .join(" · ")}
        </dd>
      </dl>
      <QueryState loading={config.loading} error={config.error} />
      {config.data && (
        <button type="button" onClick={() => setShowAll((open) => !open)} className={SMALL_BUTTON}>
          {showAll ? "Hide all settings" : "Show all settings (credentials masked)"}
        </button>
      )}
      {showAll && config.data && (
        <dl aria-label="All settings" className={`${CARD} grid grid-cols-1 gap-x-4 text-xs sm:grid-cols-[auto_1fr]`}>
          {Object.entries(config.data).map(([name, value]) => (
            <div key={name} className="contents">
              <dt className={`font-mono ${MUTED}`}>{name}</dt>
              <dd className="mb-1 font-mono break-all">{JSON.stringify(value)}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Conversations
// ---------------------------------------------------------------------------

/** Chats fetched per "Load more". */
const CONVERSATIONS_PAGE = 50;
/** The backend's cap on one page. */
const CONVERSATIONS_MAX = 500;

/** Props for {@link ConversationsSection}. */
export interface ConversationsProps extends SectionProps {
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onOpenTrace: (id: string) => void;
}

/** Every chat; open one to read its turns and citations. */
export function ConversationsSection(props: ConversationsProps) {
  const { selectedId, onSelect } = props;
  return (
    <section aria-label="Conversations" className="space-y-3">
      {selectedId === null ? (
        <ConversationList {...props} />
      ) : (
        <>
          <BackButton label="All conversations" onClick={() => onSelect(null)} />
          <ConversationDetailView key={selectedId} {...props} id={selectedId} />
        </>
      )}
    </section>
  );
}

/** The chat list, newest activity first, with "Load more". */
function ConversationList({ admin, describeError, onSelect }: ConversationsProps) {
  const [limit, setLimit] = useState(CONVERSATIONS_PAGE);
  const load = useCallback(() => admin.conversations(limit, 0), [admin, limit]);
  const page = useAdminQuery(load, describeError);
  const rows = page.data?.conversations ?? [];
  const total = page.data?.total ?? 0;
  return (
    <>
      {page.data && (
        <p className={`text-xs tabular ${MUTED}`}>
          Showing {rows.length} of {countOf(total, "conversation")}
        </p>
      )}
      <QueryState loading={page.loading} error={page.error} />
      <ul aria-label="Conversations list" className="space-y-2">
        {rows.map((chat) => (
          <li key={chat.id}>
            <button type="button" onClick={() => onSelect(chat.id)} className={ROW_BUTTON}>
              <span className="block text-sm font-medium break-words">{chat.title}</span>
              <span className={`mt-1 block text-xs tabular ${MUTED}`}>
                {countOf(chat.message_count, "message")} · last activity{" "}
                {formatIndexedAt(chat.last_message_at ?? chat.updated_at)}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {rows.length < total && limit < CONVERSATIONS_MAX && (
        <button
          type="button"
          onClick={() => setLimit((n) => Math.min(n + CONVERSATIONS_PAGE, CONVERSATIONS_MAX))}
          className={SMALL_BUTTON}
        >
          Load more conversations
        </button>
      )}
    </>
  );
}

/** One chat's turns, each answer with its citations and trace link. */
function ConversationDetailView({ admin, describeError, onOpenTrace, id }: ConversationsProps & { id: string }) {
  const load = useCallback(() => admin.conversation(id), [admin, id]);
  const chat = useAdminQuery(load, describeError);
  return (
    <>
      <QueryState loading={chat.loading} error={chat.error} />
      {chat.data && (
        <>
          <h2 className="text-base font-semibold break-words">{chat.data.title}</h2>
          <ol aria-label="Turns" className="space-y-2">
            {chat.data.messages.map((message) => (
              <li key={message.id} className={CARD}>
                <p className={`mb-1 text-xs font-medium ${MUTED}`}>
                  {message.role === "user" ? "Question" : "Answer"} · {formatIndexedAt(message.created_at)}
                </p>
                <p className="text-sm break-words whitespace-pre-wrap">{message.content}</p>
                {message.sources.length > 0 && (
                  <ul aria-label="Citations" className={`mt-2 space-y-1 text-xs ${MUTED}`}>
                    {message.sources.map((source) => (
                      <li key={source.file_path} className="font-mono break-all tabular">
                        {`${source.file_path} · score ${formatScore(source.score ?? null)} · ${countOf(source.passages ?? 1, "passage")}`}
                      </li>
                    ))}
                  </ul>
                )}
                {message.trace_id && (
                  <button type="button" onClick={() => onOpenTrace(message.trace_id ?? "")} className={`mt-2 ${SMALL_BUTTON}`}>
                    Open trace
                  </button>
                )}
              </li>
            ))}
          </ol>
        </>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Knowledge base
// ---------------------------------------------------------------------------

/** Every indexed document next to its wiki page; open one to read both. */
export function KnowledgeSection({ admin, describeError }: SectionProps) {
  const load = useCallback(() => admin.files(), [admin]);
  const files = useAdminQuery(load, describeError);
  const [open, setOpen] = useState<IndexedFilePair | null>(null);
  const pairs = files.data ? pairIndexedFiles(files.data.files) : [];
  return (
    <section aria-label="Knowledge base" className="space-y-3">
      {open === null ? (
        <>
          <QueryState loading={files.loading} error={files.error} />
          {files.data && pairs.length === 0 && <p className={`text-sm ${MUTED}`}>Nothing indexed yet.</p>}
          <ul aria-label="Indexed files" className="space-y-2">
            {pairs.map((pair) => (
              <li key={pair.key}>
                <button type="button" onClick={() => setOpen(pair)} className={ROW_BUTTON}>
                  <span className="block font-mono text-sm font-medium break-all">{pair.key}</span>
                  <span className={`mt-1 block text-xs ${MUTED}`}>
                    {pair.raw ? `document: ${countOf(pair.raw.chunks, "passage")}` : "no document"} ·{" "}
                    {pair.wiki ? `wiki page: ${countOf(pair.wiki.chunks, "passage")}` : "no wiki page"}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <>
          <BackButton label="All files" onClick={() => setOpen(null)} />
          <h2 className="font-mono text-base font-semibold break-all">{open.key}</h2>
          <div className="grid gap-3 md:grid-cols-2">
            <PassageColumn title="Document" file={open.raw?.file_path ?? null} namespace="raw" admin={admin} describeError={describeError} />
            <PassageColumn title="Wiki page" file={open.wiki?.file_path ?? null} namespace="wiki" admin={admin} describeError={describeError} />
          </div>
        </>
      )}
    </section>
  );
}

/** One side of the knowledge comparison: a file's passages, or "none". */
function PassageColumn({
  title,
  file,
  namespace,
  ...props
}: SectionProps & { title: string; file: string | null; namespace: AdminNamespace }) {
  return (
    <div className="min-w-0 space-y-2">
      <h3 className="text-sm font-semibold">{title}</h3>
      {file === null ? (
        <p className={`text-sm ${MUTED}`}>None</p>
      ) : (
        <PassageList file={file} namespace={namespace} {...props} />
      )}
    </div>
  );
}

/** A file's indexed passages in reading order. */
function PassageList({ admin, describeError, file, namespace }: SectionProps & { file: string; namespace: AdminNamespace }) {
  const load = useCallback(() => admin.chunks(file, namespace), [admin, file, namespace]);
  const chunks = useAdminQuery<{ chunks: AdminChunk[] }>(load, describeError);
  return (
    <>
      <QueryState loading={chunks.loading} error={chunks.error} />
      <ol aria-label={`${namespace} passages`} className="space-y-2">
        {(chunks.data?.chunks ?? []).map((chunk) => (
          <li key={`${chunk.page_number}-${chunk.chunk_index}`} className={CARD}>
            <p className={`mb-1 text-xs tabular ${MUTED}`}>
              page {chunk.page_number} · chunk {chunk.chunk_index}
            </p>
            <p className="text-sm break-words whitespace-pre-wrap">{chunk.content}</p>
          </li>
        ))}
      </ol>
    </>
  );
}

// ---------------------------------------------------------------------------
// Sources
// ---------------------------------------------------------------------------

/** Props for {@link SourcesSection}. */
export interface SourcesSectionProps {
  sources: SourceSummary[];
}

/** Each connected source with its last sync and error. */
export function SourcesSection({ sources }: SourcesSectionProps) {
  return (
    <section aria-label="Sources" className="space-y-2">
      {sources.length === 0 && <p className={`text-sm ${MUTED}`}>No sources connected.</p>}
      <ul className="space-y-2">
        {sources.map((source) => (
          <li key={source.id} className={CARD}>
            <p className="text-sm font-medium break-words">{source.label}</p>
            <p className={`font-mono text-xs break-all ${MUTED}`}>{source.detail}</p>
            <p className={`mt-1 text-xs tabular ${MUTED}`}>
              {source.status} · {countOf(source.documents, "document")} · {countOf(source.chunks, "passage")} · last
              sync {source.last_synced_at ? formatIndexedAt(source.last_synced_at) : "never"}
            </p>
            {source.error && <p className="mt-1 text-xs break-words text-danger">{source.error}</p>}
          </li>
        ))}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Traces
// ---------------------------------------------------------------------------

/** Traces listed at once (the backend allows up to 500). */
const TRACES_SHOWN = 100;

/** Props for {@link TracesSection}. */
export interface TracesProps extends SectionProps {
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onOpenConversation: (id: string) => void;
}

/** Recent answer traces; open one for its tier walk, passages and timings. */
export function TracesSection(props: TracesProps) {
  const { selectedId, onSelect } = props;
  return (
    <section aria-label="Traces" className="space-y-3">
      {selectedId === null ? (
        <TraceList {...props} />
      ) : (
        <>
          <BackButton label="All traces" onClick={() => onSelect(null)} />
          <TraceDetail key={selectedId} {...props} id={selectedId} />
        </>
      )}
    </section>
  );
}

/** Newest traces first, one row per question. */
function TraceList({ admin, describeError, onSelect }: TracesProps) {
  const load = useCallback(() => admin.traces(TRACES_SHOWN), [admin]);
  const traces = useAdminQuery(load, describeError);
  return (
    <>
      <QueryState loading={traces.loading} error={traces.error} />
      {traces.data && traces.data.traces.length === 0 && (
        <p className={`text-sm ${MUTED}`}>No traces yet. Each question asked adds one.</p>
      )}
      <ul aria-label="Trace list" className="space-y-2">
        {(traces.data?.traces ?? []).map((trace) => (
          <li key={trace.id}>
            <button type="button" onClick={() => onSelect(trace.id)} className={ROW_BUTTON}>
              <span className="block text-sm font-medium break-words">{trace.question}</span>
              <span className={`mt-1 block text-xs tabular ${MUTED}`}>
                {formatIndexedAt(trace.created_at)} · {trace.outcome}
                {trace.answer_tier ? ` from ${trace.answer_tier}` : ""} · {formatMs(trace.total_ms)} ·{" "}
                {trace.cited} of {countOf(trace.passages, "passage")} cited
              </span>
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}

/** A labelled block inside the trace view. */
function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <h3 className="text-sm font-semibold">{title}</h3>
      {children}
    </div>
  );
}

/** One trace: question, tier walk, passages with scores, stage timings. */
function TraceDetail({ admin, describeError, onOpenConversation, id }: TracesProps & { id: string }) {
  const load = useCallback(() => admin.trace(id), [admin, id]);
  const query = useAdminQuery(load, describeError);
  const trace = query.data;
  const cell = "border-t border-border px-2 py-1";
  return (
    <>
      <QueryState loading={query.loading} error={query.error} />
      {trace && (
        <div role="region" aria-label="Trace" className="space-y-4">
          <h2 className="text-base font-semibold break-words">{trace.question}</h2>
          <p className={`text-xs tabular ${MUTED}`}>
            {formatIndexedAt(trace.created_at)} · {trace.outcome}
            {trace.answer_tier ? ` from ${trace.answer_tier}` : ""} · mode {trace.mode} · top {trace.top_k} ·{" "}
            {trace.streamed ? "streamed" : "not streamed"}
            {trace.error ? ` · error ${trace.error}` : ""}
          </p>
          {trace.conversation_id && (
            <button type="button" onClick={() => onOpenConversation(trace.conversation_id ?? "")} className={SMALL_BUTTON}>
              Open conversation
            </button>
          )}
          <Block title="Tier walk">
            <ol className="list-decimal space-y-0.5 pl-5 text-sm">
              {tierWalk(trace).map((line, index) => {
                // Agentic checks on this tier (#171), nested under it.
                const checks = trace.tiers[index] ? roundLines(trace.tiers[index]) : [];
                return (
                  <li key={line}>
                    {line}
                    {checks.length > 0 && (
                      <ul className={`list-disc pl-5 text-xs ${MUTED}`}>
                        {checks.map((check) => (
                          <li key={check}>{check}</li>
                        ))}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ol>
          </Block>
          <Block title="Passages">
            {trace.passages.length === 0 ? (
              <p className={`text-sm ${MUTED}`}>None retrieved.</p>
            ) : (
              // The one wide table: it scrolls inside its own box, never the page.
              // Score and cited come first so a phone shows them unscrolled.
              <div className="overflow-x-auto">
                <table className="w-full min-w-[36rem] text-left text-xs tabular">
                  <thead className={`font-medium ${MUTED}`}>
                    <tr>
                      <th className="px-2 py-1">Rank</th>
                      <th className="px-2 py-1">Score</th>
                      <th className="px-2 py-1">Cited</th>
                      <th className="px-2 py-1">Tier</th>
                      <th className="px-2 py-1">Round</th>
                      <th className="px-2 py-1">File</th>
                      <th className="px-2 py-1">Page · chunk</th>
                    </tr>
                  </thead>
                  <tbody>
                    {trace.passages.map((passage) => (
                      <tr key={`${passage.tier}-${passage.rank}`}>
                        <td className={`${cell} font-mono`}>{passage.rank}</td>
                        <td className={`${cell} font-mono`}>{formatScore(passage.score)}</td>
                        <td className={cell}>
                          {passage.cited ? <Check size={14} aria-label="cited" className="text-success" /> : ""}
                        </td>
                        <td className={cell}>{passage.tier}</td>
                        <td className={`${cell} font-mono`}>{passage.round ?? 1}</td>
                        <td className={`${cell} font-mono break-all`}>{passage.file_path}</td>
                        <td className={`${cell} font-mono`}>
                          {passage.page_number ?? "—"} · {passage.chunk_index ?? "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Block>
          <Block title="Timings">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 text-sm">
              {(
                [
                  ["HyDE", trace.timings.hyde_ms],
                  ["Embed", trace.timings.embed_ms],
                  ["Retrieve", trace.timings.retrieve_ms],
                  ["Generate", trace.timings.generate_ms],
                  ["First token", trace.timings.first_token_ms],
                  ["Total", trace.timings.total_ms],
                ] as [string, number | null][]
              ).map(([label, ms]) => (
                <div key={label} className="contents">
                  <dt className={MUTED}>{label}</dt>
                  <dd className="font-mono tabular">{formatMs(ms)}</dd>
                </div>
              ))}
            </dl>
          </Block>
          {Object.keys(trace.config).length > 0 && (
            <Block title="Settings in force">
              <p className={`font-mono text-xs break-all ${MUTED}`}>
                {Object.entries(trace.config)
                  .map(([name, value]) => `${name}: ${JSON.stringify(value)}`)
                  .join(" · ")}
              </p>
            </Block>
          )}
        </div>
      )}
    </>
  );
}
