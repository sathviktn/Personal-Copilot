/**
 * Actions section of the owner's admin page (#185): the four destructive
 * admin routes (clear conversations, clear the index by namespace, clear
 * reminders, reset), each behind a typed confirmation.
 *
 * Safety decisions:
 *
 * - **Typed confirmation.** The dialog states what will be deleted, with
 *   current counts, and that it cannot be undone (wording in
 *   `adminDisplay.ACTIONS`). "Delete" stays disabled until the owner types
 *   the action's confirm word, so one stray click cannot wipe data.
 * - **Disabled while a job writes.** Ingest, wiki compile or a source sync
 *   in progress disables every action (`runningJobs`), not only reset: a
 *   clear under a running ingest would be refilled half-way. The backend
 *   still answers 409 for reset if a job starts in the meantime; that
 *   message is shown as it comes.
 * - **Report what went.** Each route returns the rows it removed; the
 *   section shows that and asks the page to re-read its counts.
 */
import { AlertTriangle, Loader2 } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";
import type { AdminApi, AdminRemoved, AdminStats } from "../api/admin";
import type { SourceSummary } from "../api/client";
import { ACTIONS, actionBlockedReason, removedSummary, runningJobs } from "../adminDisplay";
import type { AdminAction } from "../adminDisplay";

/** Props for {@link AdminActions}. */
export interface AdminActionsProps {
  admin: AdminApi;
  stats: AdminStats;
  sources: SourceSummary[];
  dark: boolean;
  /** Re-read counts after an action (succeeded or refused). */
  onDone: () => Promise<void>;
  /** Page-level wording for a failed call (re-locks on 401/404). */
  describeError: (error: unknown) => string;
}

/** The admin route behind each action. */
function runAction(admin: AdminApi, id: AdminAction["id"]): Promise<AdminRemoved> {
  switch (id) {
    case "conversations":
      return admin.clearConversations();
    case "index-wiki":
      return admin.clearIndex("wiki");
    case "index-raw":
      return admin.clearIndex("raw");
    case "index-all":
      return admin.clearIndex("all");
    case "reminders":
      return admin.clearReminders();
    case "reset":
      return admin.reset();
  }
}

/** Destructive actions with typed confirmation. */
export function AdminActions({ admin, stats, sources, dark, onDone, describeError }: AdminActionsProps) {
  const [pending, setPending] = useState<AdminAction | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const blocked = actionBlockedReason(runningJobs(stats, sources));
  const card = dark ? "rounded-lg border border-neutral-800 p-3" : "rounded-lg border border-neutral-200 p-3";
  const danger =
    "rounded-md border border-red-600 px-3 py-1.5 text-xs font-medium text-red-600 hover:bg-red-600 hover:text-white disabled:cursor-not-allowed disabled:opacity-50";

  /** Run the confirmed action and report what it removed. */
  async function confirm(action: AdminAction) {
    setError(null);
    setResult(null);
    try {
      setResult(removedSummary(await runAction(admin, action.id)));
      setPending(null);
    } catch (failure) {
      setError(describeError(failure));
    }
    await onDone();
  }

  return (
    <section aria-label="Actions" className="space-y-3">
      <p className={dark ? "text-sm text-neutral-400" : "text-sm text-neutral-500"}>
        Each action deletes data for good. Nothing here touches your files on disk.
      </p>
      {blocked && (
        <p className="flex items-center gap-2 text-sm text-amber-600">
          <AlertTriangle size={14} />
          {blocked}
        </p>
      )}
      {result && (
        <p role="status" className="text-sm text-emerald-600">
          {result}
        </p>
      )}
      {error && pending === null && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}
      <ul className="space-y-2">
        {ACTIONS.map((action) => (
          <li key={action.id} className={`${card} flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between`}>
            <p className="text-sm">{action.describe(stats)}</p>
            <button
              type="button"
              className={`${danger} shrink-0`}
              disabled={blocked !== null}
              onClick={() => {
                setError(null);
                setPending(action);
              }}
            >
              {action.title}
            </button>
          </li>
        ))}
      </ul>
      {pending && (
        <ConfirmDialog
          action={pending}
          stats={stats}
          dark={dark}
          error={error}
          disabled={blocked !== null}
          onCancel={() => {
            setPending(null);
            setError(null);
          }}
          onConfirm={() => confirm(pending)}
        />
      )}
    </section>
  );
}

/** Props for {@link ConfirmDialog}. */
interface ConfirmDialogProps {
  action: AdminAction;
  stats: AdminStats;
  dark: boolean;
  error: string | null;
  disabled: boolean;
  onCancel: () => void;
  onConfirm: () => Promise<void>;
}

/** Modal that names what is deleted and waits for the typed confirm word. */
function ConfirmDialog({ action, stats, dark, error, disabled, onCancel, onConfirm }: ConfirmDialogProps) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const matches = typed.trim() === action.confirmWord;
  const inputId = `confirm-${action.id}`;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!matches || busy || disabled) return;
    setBusy(true);
    try {
      await onConfirm();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby={`${inputId}-title`}
        onSubmit={(event) => void submit(event)}
        onKeyDown={(event) => {
          if (event.key === "Escape") onCancel();
        }}
        className={
          dark
            ? "w-full max-w-md space-y-3 rounded-lg border border-neutral-800 bg-neutral-900 p-4 text-neutral-100"
            : "w-full max-w-md space-y-3 rounded-lg border border-neutral-200 bg-white p-4 text-neutral-900"
        }
      >
        <h2 id={`${inputId}-title`} className="text-base font-semibold">
          {action.title}?
        </h2>
        <p className="text-sm">{action.describe(stats)}</p>
        <label htmlFor={inputId} className="block text-sm">
          Type <code className="font-mono font-semibold">{action.confirmWord}</code> to confirm
        </label>
        <input
          id={inputId}
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
          autoComplete="off"
          spellCheck={false}
          autoFocus
          className={
            dark
              ? "w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-1.5 text-sm"
              : "w-full rounded-md border border-neutral-300 bg-white px-3 py-1.5 text-sm"
          }
        />
        {error && (
          <p role="alert" className="text-sm text-red-600">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            className={
              dark
                ? "rounded-md border border-neutral-700 px-3 py-1.5 text-sm hover:bg-neutral-800"
                : "rounded-md border border-neutral-300 px-3 py-1.5 text-sm hover:bg-neutral-100"
            }
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={!matches || busy || disabled}
            className="inline-flex items-center gap-1 rounded-md bg-red-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy && <Loader2 size={14} className="animate-spin" />}
            Delete
          </button>
        </div>
      </form>
    </div>
  );
}
