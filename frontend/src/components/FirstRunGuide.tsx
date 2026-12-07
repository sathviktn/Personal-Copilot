/**
 * First-run guide (#207): from an empty app to the first cited answer.
 *
 * Rendered by `ChatView` in place of the empty chat state while
 * `useFirstRun` says this is a first run. It is a card in the transcript
 * area, never a modal: the composer, sidebar and Artifacts pane all stay
 * usable around it. Three steps:
 *
 * 1. **Check your setup**: database, Ollama, embedding model and chat model
 *    from `/health` (`readinessRows`), each with the command that fixes it.
 *    `useHealth` re-probes every 30 s, so the rows update on their own.
 * 2. **Add your documents**: buttons that open the shared `IngestPanel`'s
 *    pickers (the same flow as the chat's Upload menus) or the Sources view
 *    for a folder path. Ingestion itself is untouched; the guide mirrors the
 *    panel's status, and the per-file detail stays in the Artifacts pane.
 * 3. **Ask a first question**: neutral example prompts that fill the
 *    composer. Nothing is sent and no answer is pre-written.
 *
 * Presentational only: the shell passes data and callbacks. Layout follows
 * the "Index" design: a heading area, then one bordered panel per step with
 * a status pill (`badgeClass`); a step that can't be reached yet is dimmed,
 * never hidden. Colours are theme tokens, so nothing branches on the theme.
 * Buttons wrap so the guide fits a 375 px phone without sideways scrolling.
 */
import { useId } from "react";
import type { ReactNode } from "react";
import {
  CheckCircle2,
  CircleDashed,
  FileUp,
  FolderOpen,
  FolderPlus,
  Loader2,
  MessageSquareText,
  X,
  XCircle,
} from "lucide-react";
import type { HealthResponse, IngestStatus, KnowledgeFile } from "../api/client";
import {
  examplePrompts,
  ingestProgressLine,
  readinessRows,
} from "../firstRunDisplay";
import type { ReadinessRow, ReadinessState } from "../firstRunDisplay";
import { badgeClass, buttonClass, cardClass, cx } from "./ui/styles";
import type { BadgeTone } from "./ui/styles";
import { countOf } from "../text";

/** Props for {@link FirstRunGuide}. */
export interface FirstRunGuideProps {
  /** Latest `/health`; null before the first probe answers. */
  health: HealthResponse | null;
  /** Indexed documents from the knowledge summary (0 on a first run). */
  indexedFiles: number;
  /** Indexed documents, for the example prompt that names one. */
  files: KnowledgeFile[];
  /** Status mirrored from the shared `IngestPanel`; null before any upload. */
  ingest: IngestStatus | null;
  /** Open the shared folder picker. */
  onChooseFolder: () => void;
  /** Open the shared file picker. */
  onChooseFiles: () => void;
  /** Open the Sources view to connect a folder by its path. */
  onAddFolderPath: () => void;
  /** Put an example prompt into the composer (not sent). */
  onUsePrompt: (text: string) => void;
  /** Hide the guide for good. */
  onDismiss: () => void;
}

/** Tone of a step's status pill. */
type Tone = "done" | "active" | "waiting" | "problem";

/** Badge tone for each step tone: ready → success, to do → accent, waiting → neutral, problem → warning. */
const PILL_TONE: Record<Tone, BadgeTone> = {
  done: "success",
  active: "accent",
  waiting: "neutral",
  problem: "warning",
};

/** Props for {@link Step}. */
interface StepProps {
  n: number;
  title: string;
  status: string;
  tone: Tone;
  /** Step can't be acted on yet: shown dimmed, never hidden. */
  unreachable?: boolean;
  children: ReactNode;
}

/** One numbered step panel: header row (number, title, status pill), then body. Named "Step n: title". */
function Step({ n, title, status, tone, unreachable = false, children }: StepProps) {
  const headingId = useId();
  return (
    <li aria-labelledby={headingId} className={cx(cardClass(), unreachable && "opacity-70")}>
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-border px-4 py-3">
        <div className="flex min-w-0 items-baseline gap-2.5">
          {/* Decorative: the heading's sr-only prefix already says "Step n". */}
          <span aria-hidden="true" className="font-mono text-xs text-text-muted tabular">
            {n}
          </span>
          <h3 id={headingId} className="text-sm font-semibold text-text">
            <span className="sr-only">Step {n}: </span>
            {title}
          </h3>
        </div>
        <span className={badgeClass(PILL_TONE[tone])}>{status}</span>
      </div>
      <div className="space-y-3 px-4 py-3 text-sm text-text-muted">{children}</div>
    </li>
  );
}

/** Icon for a readiness row's state. */
function RowIcon({ state }: { state: ReadinessState }) {
  if (state === "ready") {
    return <CheckCircle2 size={14} className="mt-0.5 shrink-0 text-success" aria-hidden="true" />;
  }
  if (state === "not_ready") {
    return <XCircle size={14} className="mt-0.5 shrink-0 text-warning" aria-hidden="true" />;
  }
  return <CircleDashed size={14} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />;
}

/** One readiness check with its fix command when it is not ready. */
function ReadinessItem({ row }: { row: ReadinessRow }) {
  return (
    <li className="flex min-w-0 gap-2 rounded-md bg-surface px-2.5 py-2">
      <RowIcon state={row.state} />
      <div className="min-w-0 flex-1">
        <p className="flex min-w-0 items-baseline justify-between gap-2">
          <span className="font-medium text-text">{row.label}</span>
          {/* Visually the status sits right-aligned; the separator stays for screen readers and text queries. */}
          <span className="sr-only"> · </span>
          <span className="truncate font-mono text-xs text-text-muted">{row.status}</span>
        </p>
        <p className="text-xs">{row.detail}</p>
        {row.command && (
          // break-all: a long model name must wrap, not widen the page.
          <code className="mt-1 inline-block break-all rounded-sm bg-surface-sunken px-1.5 py-0.5 font-mono text-xs text-text">
            {row.command}
          </code>
        )}
      </div>
    </li>
  );
}

/** Step 1's pill: any problem wins, then anything unknown, else ready. */
function readinessSummary(rows: ReadinessRow[]): { status: string; tone: Tone } {
  if (rows.some((row) => row.state === "not_ready")) return { status: "Not ready yet", tone: "problem" };
  if (rows.some((row) => row.state === "checking")) return { status: "Checking…", tone: "waiting" };
  return { status: "Ready", tone: "done" };
}

/** Step 2's pill from the index count and the mirrored ingest status. */
function addSummary(indexedFiles: number, ingest: IngestStatus | null): { status: string; tone: Tone } {
  if (indexedFiles > 0) {
    return {
      status: `${countOf(indexedFiles, "document")} indexed`,
      tone: "done",
    };
  }
  if (ingest?.state === "running") return { status: "Indexing…", tone: "active" };
  if (ingest?.state === "error") return { status: "Needs attention", tone: "problem" };
  return { status: "To do", tone: "active" };
}

/**
 * Step 3's example-prompt buttons. Hand-rolled rather than `buttonClass`
 * because a prompt can wrap to two lines (the recipe is single-line, fixed height).
 */
const PROMPT_BUTTON =
  "flex min-w-0 items-center gap-2 rounded-md border border-border bg-surface-raised px-3 py-2 text-left text-sm " +
  "text-text transition-colors duration-150 hover:border-border-strong hover:bg-surface-hover active:translate-y-px";

/** Step 2 body: pickers in a drop-zone-style well, the folder-path route, and mirrored progress. */
function AddDocuments(props: FirstRunGuideProps) {
  const { indexedFiles, ingest, onChooseFolder, onChooseFiles, onAddFolderPath } = props;
  if (indexedFiles > 0) {
    return <p>Your documents are indexed. You can add more any time from the upload button below.</p>;
  }
  const running = ingest?.state === "running";
  return (
    <>
      {/* Dashed well: reads as a drop zone, though the buttons open the pickers (no drag and drop here). */}
      <div className="flex flex-col gap-3 rounded-md border border-dashed border-border-strong bg-surface p-3 sm:flex-row sm:items-center sm:justify-between">
        <p className="min-w-0 text-xs text-text-muted">
          Pick a folder or a few files (Markdown, text, PDF, Word, PowerPoint). They are read, split
          into passages and indexed here; per-file progress shows in the Artifacts pane.
        </p>
        <div className="flex shrink-0 flex-wrap gap-2">
          <button type="button" onClick={onChooseFolder} disabled={running} className={buttonClass("primary", "sm")}>
            <FolderOpen size={14} aria-hidden="true" />
            Choose a folder
          </button>
          <button type="button" onClick={onChooseFiles} disabled={running} className={buttonClass("secondary", "sm")}>
            <FileUp size={14} aria-hidden="true" />
            Choose files
          </button>
          <button type="button" onClick={onAddFolderPath} className={buttonClass("secondary", "sm")}>
            <FolderPlus size={14} aria-hidden="true" />
            Add a folder by path
          </button>
        </div>
      </div>
      {running && ingest && (
        <div className="space-y-1">
          <p className="flex items-center gap-2 text-xs">
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
            {ingestProgressLine(ingest)}
          </p>
          <div
            role="progressbar"
            aria-label="Indexing progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(ingest.progress)}
            className="h-1.5 w-full overflow-hidden rounded-full bg-surface-sunken"
          >
            <div
              className="h-full rounded-full bg-accent transition-all duration-300"
              style={{ width: `${Math.min(100, Math.max(0, ingest.progress))}%` }}
            />
          </div>
        </div>
      )}
      {ingest?.state === "error" && (
        <p role="alert" className="text-xs text-danger">
          {ingestProgressLine(ingest)}
        </p>
      )}
    </>
  );
}

/** Step 3 body: example prompts once something is indexed. */
function AskFirst({ indexedFiles, files, onUsePrompt }: FirstRunGuideProps) {
  if (indexedFiles === 0) {
    return <p>Example questions appear here after your documents are indexed.</p>;
  }
  return (
    <>
      <p>
        Pick one to put it in the box below, or type your own. Answers come only from your
        documents and cite the files they used; if your documents don't cover a question, it says so.
      </p>
      <div className="flex flex-wrap gap-2">
        {examplePrompts(files).map((prompt) => (
          <button key={prompt} type="button" onClick={() => onUsePrompt(prompt)} className={PROMPT_BUTTON}>
            <MessageSquareText size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
            <span className="min-w-0 break-words">{prompt}</span>
          </button>
        ))}
      </div>
    </>
  );
}

/**
 * The first-run guide: a heading area, then one panel per step.
 *
 * The region itself carries no card chrome (`bg-surface`, the page colour);
 * each step is its own raised panel, so the sequence reads as three stacked blocks.
 */
export function FirstRunGuide(props: FirstRunGuideProps) {
  const { health, indexedFiles, ingest, onDismiss } = props;
  const titleId = useId();
  const rows = readinessRows(health);
  const readiness = readinessSummary(rows);
  const add = addSummary(indexedFiles, ingest);
  const indexed = indexedFiles > 0;

  return (
    <section aria-labelledby={titleId} className="mx-auto w-full max-w-2xl bg-surface text-text">
      <div className="flex items-start justify-between gap-3">
        <h2 id={titleId} className="text-lg font-semibold text-text">
          Get started
        </h2>
        <button type="button" onClick={onDismiss} className={buttonClass("ghost", "sm")}>
          <X size={14} aria-hidden="true" />
          Skip guide
        </button>
      </div>
      {/* Outside the header row so it uses the full width on phones. */}
      <p className="mt-1 text-sm text-text-muted">
        Three steps to your first answer from your own documents. Everything runs on this
        computer: your files, their index and the language models. Nothing leaves this machine.
      </p>

      <ol aria-label="Setup steps" className="mt-5 space-y-3">
        <Step n={1} title="Check your setup" status={readiness.status} tone={readiness.tone}>
          {/* Two columns from sm up; one on phones so long model names keep room. */}
          <ul aria-label="Readiness checks" className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {rows.map((row) => (
              <ReadinessItem key={row.id} row={row} />
            ))}
          </ul>
          {readiness.tone !== "done" && (
            <p className="text-xs">The app checks again every 30 seconds.</p>
          )}
        </Step>
        <Step n={2} title="Add your documents" status={add.status} tone={add.tone}>
          <AddDocuments {...props} />
        </Step>
        <Step
          n={3}
          title="Ask a first question"
          status={indexed ? "Your turn" : "After step 2"}
          tone={indexed ? "active" : "waiting"}
          unreachable={!indexed}
        >
          <AskFirst {...props} />
        </Step>
      </ol>
    </section>
  );
}
