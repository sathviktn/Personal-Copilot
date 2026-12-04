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
 *
 * Styling uses theme tokens (`ui/styles`): action buttons are `danger`
 * outlines, the dialog's final Delete is a filled danger button.
 */
import { AlertTriangle, Loader2 } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";
import type { AdminApi, AdminRemoved, AdminStats } from "../api/admin";
import type { SourceSummary } from "../api/client";
import { ACTIONS, actionBlockedReason, removedSummary, runningJobs } from "../adminDisplay";
import type { AdminAction } from "../adminDisplay";
import { buttonClass, cardClass, cx, dialogBackdropClass, dialogPanelClass, inputClass } from "./ui/styles";

/** Props for {@link AdminActions}. */
export interface AdminActionsProps {
  admin: AdminApi;
  stats: AdminStats;
  sources: SourceSummary[];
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
export function AdminActions({ admin, stats, sources, onDone, describeError }: AdminActionsProps) {
  const [pending, setPending] = useState<AdminAction | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const blocked = actionBlockedReason(runningJobs(stats, sources));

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
      <p className="text-sm text-text-muted">
        Each action deletes data for good. Nothing here touches your files on disk.
      </p>
      {blocked && (
        <p className="flex items-center gap-2 text-sm text-warning">
          <AlertTriangle size={14} aria-hidden="true" />
          {blocked}
        </p>
      )}
      {result && (
        <p role="status" className="text-sm text-success">
          {result}
        </p>
      )}
      {error && pending === null && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
      <ul className="space-y-2">
        {ACTIONS.map((action) => (
          <li key={action.id} className={cx(cardClass(), "flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between")}>
            <p className="min-w-0 text-sm tabular">{action.describe(stats)}</p>
            <button
              type="button"
              className={buttonClass("danger", "sm")}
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
  error: string | null;
  disabled: boolean;
  onCancel: () => void;
  onConfirm: () => Promise<void>;
}

/** Modal that names what is deleted and waits for the typed confirm word. */
function ConfirmDialog({ action, stats, error, disabled, onCancel, onConfirm }: ConfirmDialogProps) {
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
    <div className={dialogBackdropClass()}>
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby={`${inputId}-title`}
        onSubmit={(event) => void submit(event)}
        onKeyDown={(event) => {
          if (event.key === "Escape") onCancel();
        }}
        className={cx(dialogPanelClass(), "space-y-3")}
      >
        <h2 id={`${inputId}-title`} className="text-base font-semibold">
          {action.title}?
        </h2>
        <p className="text-sm tabular">{action.describe(stats)}</p>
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
          className={cx(inputClass(), "font-mono")}
        />
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            className={buttonClass("secondary")}
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={!matches || busy || disabled}
            // Filled danger: the one irreversible step gets the heaviest weight.
            // text-surface-raised is white in light mode and near-black on the
            // lighter dark-mode danger red, so both themes keep contrast.
            // (Written out rather than layered on buttonClass("primary"): two bg-*
            // utilities on one element resolve by stylesheet order, not class order.)
            className={
              "inline-flex h-9 items-center justify-center gap-1.5 rounded-md bg-danger px-3.5 text-sm font-medium " +
              "whitespace-nowrap text-surface-raised transition-colors duration-150 hover:bg-danger/90 " +
              "active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-danger " +
              "disabled:active:translate-y-0"
            }
          >
            {busy && <Loader2 size={14} className="animate-spin" />}
            Delete
          </button>
        </div>
      </form>
    </div>
  );
}
