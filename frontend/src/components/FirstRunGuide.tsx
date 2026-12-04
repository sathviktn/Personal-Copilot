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
 * Presentational only: the shell passes data and callbacks. Theme classes
 * follow the shell's light/dark pairs (#159); buttons wrap so the card fits
 * a 375 px phone without sideways scrolling.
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
import { isDarkTheme } from "../theme";
import type { ThemeMode } from "./SettingsPage";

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
  theme: ThemeMode;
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

/** Colour classes for a status pill, per theme. */
function pillClass(tone: Tone, dark: boolean): string {
  const base = "shrink-0 rounded-full px-2 py-0.5 text-xs font-medium";
  const tones: Record<Tone, string> = dark
    ? {
        done: "bg-emerald-950 text-emerald-300",
        active: "bg-sky-950 text-sky-300",
        waiting: "bg-neutral-800 text-neutral-400",
        problem: "bg-amber-950 text-amber-300",
      }
    : {
        done: "bg-emerald-50 text-emerald-700",
        active: "bg-sky-50 text-sky-700",
        waiting: "bg-neutral-100 text-neutral-500",
        problem: "bg-amber-50 text-amber-800",
      };
  return `${base} ${tones[tone]}`;
}

/** Props for {@link Step}. */
interface StepProps {
  n: number;
  title: string;
  status: string;
  tone: Tone;
  dark: boolean;
  children: ReactNode;
}

/** One numbered step: heading, status pill, body. Named "Step n: title". */
function Step({ n, title, status, tone, dark, children }: StepProps) {
  const headingId = useId();
  const muted = dark ? "text-neutral-400" : "text-neutral-500";
  return (
    <li aria-labelledby={headingId} className="flex gap-3">
      <span
        aria-hidden="true"
        className={
          tone === "done"
            ? "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-xs font-semibold text-white"
            : dark
              ? "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-neutral-600 text-xs font-semibold text-neutral-300"
              : "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-neutral-300 text-xs font-semibold text-neutral-600"
        }
      >
        {n}
      </span>
      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <h3 id={headingId} className="text-sm font-semibold">
            <span className="sr-only">Step {n}: </span>
            {title}
          </h3>
          <span className={pillClass(tone, dark)}>{status}</span>
        </div>
        <div className={`space-y-2 text-sm ${muted}`}>{children}</div>
      </div>
    </li>
  );
}

/** Icon for a readiness row's state. */
function RowIcon({ state }: { state: ReadinessState }) {
  if (state === "ready") {
    return <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-emerald-600" aria-hidden="true" />;
  }
  if (state === "not_ready") {
    return <XCircle size={16} className="mt-0.5 shrink-0 text-amber-600" aria-hidden="true" />;
  }
  return <CircleDashed size={16} className="mt-0.5 shrink-0 text-neutral-400" aria-hidden="true" />;
}

/** One readiness check with its fix command when it is not ready. */
function ReadinessItem({ row, dark }: { row: ReadinessRow; dark: boolean }) {
  return (
    <li className="flex gap-2">
      <RowIcon state={row.state} />
      <div className="min-w-0">
        <p>
          <span className={dark ? "font-medium text-neutral-100" : "font-medium text-neutral-900"}>
            {row.label}
          </span>
          {" · "}
          <span>{row.status}</span>
        </p>
        <p className="text-xs">{row.detail}</p>
        {row.command && (
          // break-all: a long model name must wrap, not widen the page.
          <code
            className={
              dark
                ? "mt-1 inline-block break-all rounded bg-neutral-800 px-1.5 py-0.5 text-xs text-neutral-100"
                : "mt-1 inline-block break-all rounded bg-neutral-100 px-1.5 py-0.5 text-xs text-neutral-900"
            }
          >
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
      status: `${indexedFiles} document${indexedFiles === 1 ? "" : "s"} indexed`,
      tone: "done",
    };
  }
  if (ingest?.state === "running") return { status: "Indexing…", tone: "active" };
  if (ingest?.state === "error") return { status: "Needs attention", tone: "problem" };
  return { status: "To do", tone: "active" };
}

/** Secondary button classes shared by step 2's actions and step 3's prompts. */
function buttonClass(dark: boolean): string {
  return dark
    ? "flex items-center gap-2 rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-left text-sm text-neutral-100 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
    : "flex items-center gap-2 rounded-md border border-neutral-300 bg-white px-3 py-2 text-left text-sm text-neutral-800 hover:border-neutral-500 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50";
}

/** Step 2 body: pickers, the folder-path route, and mirrored progress. */
function AddDocuments(props: FirstRunGuideProps & { dark: boolean }) {
  const { indexedFiles, ingest, dark, onChooseFolder, onChooseFiles, onAddFolderPath } = props;
  if (indexedFiles > 0) {
    return <p>Your documents are indexed. You can add more any time from the upload button below.</p>;
  }
  const running = ingest?.state === "running";
  return (
    <>
      <p>
        Pick a folder or a few files (Markdown, text, PDF, Word, PowerPoint). They are read, split
        into passages and indexed here; per-file progress shows in the Artifacts pane.
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={onChooseFolder} disabled={running} className={buttonClass(dark)}>
          <FolderOpen size={16} aria-hidden="true" />
          Choose a folder
        </button>
        <button type="button" onClick={onChooseFiles} disabled={running} className={buttonClass(dark)}>
          <FileUp size={16} aria-hidden="true" />
          Choose files
        </button>
        <button type="button" onClick={onAddFolderPath} className={buttonClass(dark)}>
          <FolderPlus size={16} aria-hidden="true" />
          Add a folder by path
        </button>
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
            className={dark ? "h-1.5 w-full overflow-hidden rounded-full bg-neutral-800" : "h-1.5 w-full overflow-hidden rounded-full bg-neutral-200"}
          >
            <div
              className="h-full rounded-full bg-emerald-500 transition-all duration-300"
              style={{ width: `${Math.min(100, Math.max(0, ingest.progress))}%` }}
            />
          </div>
        </div>
      )}
      {ingest?.state === "error" && (
        <p role="alert" className="text-xs text-red-600">
          {ingestProgressLine(ingest)}
        </p>
      )}
    </>
  );
}

/** Step 3 body: example prompts once something is indexed. */
function AskFirst({ indexedFiles, files, dark, onUsePrompt }: FirstRunGuideProps & { dark: boolean }) {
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
          <button key={prompt} type="button" onClick={() => onUsePrompt(prompt)} className={buttonClass(dark)}>
            <MessageSquareText size={16} className="shrink-0" aria-hidden="true" />
            <span className="min-w-0 break-words">{prompt}</span>
          </button>
        ))}
      </div>
    </>
  );
}

/** The first-run guide card. */
export function FirstRunGuide(props: FirstRunGuideProps) {
  const { health, indexedFiles, ingest, theme, onDismiss } = props;
  const dark = isDarkTheme(theme);
  const titleId = useId();
  const rows = readinessRows(health);
  const readiness = readinessSummary(rows);
  const add = addSummary(indexedFiles, ingest);
  const indexed = indexedFiles > 0;

  return (
    <section
      aria-labelledby={titleId}
      className={
        dark
          ? "mx-auto w-full max-w-2xl rounded-xl border border-neutral-800 bg-neutral-900 p-4 text-neutral-100 sm:p-6"
          : "mx-auto w-full max-w-2xl rounded-xl border border-neutral-200 bg-white p-4 text-neutral-900 shadow-sm sm:p-6"
      }
    >
      <div className="flex items-start justify-between gap-3">
        <h2 id={titleId} className="text-base font-semibold">
          Get started
        </h2>
        <button
          type="button"
          onClick={onDismiss}
          className={
            dark
              ? "flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-neutral-400 hover:bg-neutral-800 hover:text-neutral-200"
              : "flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-neutral-500 hover:bg-neutral-100 hover:text-neutral-800"
          }
        >
          <X size={14} aria-hidden="true" />
          Skip guide
        </button>
      </div>
      {/* Outside the header row so it uses the full card width on phones. */}
      <p className={dark ? "mt-1 text-sm text-neutral-400" : "mt-1 text-sm text-neutral-500"}>
        Three steps to your first answer from your own documents. Everything runs on this
        computer: your files, their index and the language models. Nothing leaves this machine.
      </p>

      <ol aria-label="Setup steps" className="mt-5 space-y-6">
        <Step n={1} title="Check your setup" status={readiness.status} tone={readiness.tone} dark={dark}>
          <ul aria-label="Readiness checks" className="space-y-2">
            {rows.map((row) => (
              <ReadinessItem key={row.id} row={row} dark={dark} />
            ))}
          </ul>
          {readiness.tone !== "done" && (
            <p className="text-xs">The app checks again every 30 seconds.</p>
          )}
        </Step>
        <Step n={2} title="Add your documents" status={add.status} tone={add.tone} dark={dark}>
          <AddDocuments {...props} dark={dark} />
        </Step>
        <Step
          n={3}
          title="Ask a first question"
          status={indexed ? "Your turn" : "After step 2"}
          tone={indexed ? "active" : "waiting"}
          dark={dark}
        >
          <AskFirst {...props} dark={dark} />
        </Step>
      </ol>
    </section>
  );
}
