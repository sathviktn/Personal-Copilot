/**
 * Upcoming panel: bill reminders planned from Gmail, in four groups —
 * *Due*, *Upcoming (next 30 days)*, *Needs your check* (#80, design §7 of
 * `docs/proactive-assistant.md`) and a collapsed *Later* (#146).
 *
 * Presentational, like `SourcesPanel`: the groups come from `useReminders`
 * and every button raises one `ReminderUpdateRequest` through `onAct`.
 *
 * Load-bearing decisions:
 *   - **Every item cites its source from local data.** Evidence quote,
 *     sender, subject and received date are rendered from the row already in
 *     memory, so they stay visible with no network; the Gmail link is only a
 *     convenience on top.
 *   - **Buttons mirror the backend's transition table.** Confirmed items get
 *     Done / Snooze 1 day / Dismiss; review items get Confirm / Edit /
 *     Dismiss and *no* Snooze, because `snooze` from `needs_review` is a 409
 *     (the scheduler's `snoozed → due` flip must never skip review).
 *   - **The edit form sends only changed fields** (`buildEditRequest`) and
 *     stays open with the typed values when the save is rejected, so a 422
 *     doesn't throw away what the user typed.
 *   - **Later is a collapsed disclosure, not a fourth always-open list**
 *     (#146). Confirmed reminders due beyond 30 days must stay reachable and
 *     actionable, but an annual renewal eleven months away should not push
 *     this month's bills down the page. Its rows are the same `ReminderItem`
 *     with the same buttons as Upcoming; an empty Later renders nothing.
 */
import {
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  ExternalLink,
  Pencil,
  X,
} from "lucide-react";
import { useId, useState } from "react";
import type { Reminder, ReminderUpdateRequest } from "../api/client";
import type { ReminderGroups } from "../hooks/useReminders";
import {
  buildEditRequest,
  draftFromReminder,
  formatAmount,
  formatDueDate,
  gmailMessageUrl,
  reminderName,
  snoozeUntil,
} from "../reminderDisplay";
import type { EditDraft } from "../reminderDisplay";
import { isDarkTheme } from "../theme";
import type { ThemeMode } from "./SettingsPage";

/** Raise one action for one reminder; resolves `true` if the backend accepted it. */
type ActHandler = (id: string, req: ReminderUpdateRequest) => Promise<boolean>;

/** Props for {@link UpcomingPanel}. */
export interface UpcomingPanelProps {
  /** The four sorted lists from `useReminders`. */
  groups: ReminderGroups;
  /** True until the first load settles. */
  loading: boolean;
  /** Load failure message, or `null`. Items already loaded are still shown. */
  error: string | null;
  theme: ThemeMode;
  onAct: ActHandler;
  onClose: () => void;
}

/** Which buttons an item gets — decided by its group, not re-derived per row. */
type ItemKind = "confirmed" | "review";

/** Tailwind class strings that differ between the light and dark palettes. */
interface Palette {
  muted: string;
  card: string;
  input: string;
  button: string;
  quote: string;
}

/** Resolve the palette once per render instead of branching in every element. */
function paletteFor(dark: boolean): Palette {
  return dark
    ? {
        muted: "text-neutral-500",
        card: "rounded-lg border border-neutral-800 bg-neutral-900 p-3",
        // `color-scheme: dark` makes the native date picker icon light too.
        input:
          "w-full rounded-md border border-neutral-700 bg-neutral-950 px-2 py-1.5 text-sm text-neutral-100 [color-scheme:dark]",
        button:
          "flex items-center gap-1 rounded-md border border-neutral-700 px-2 py-1 text-xs text-neutral-200 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50",
        quote:
          "mt-2 border-l-2 border-neutral-700 pl-3 text-sm italic text-neutral-300",
      }
    : {
        muted: "text-neutral-400",
        card: "rounded-lg border border-neutral-200 bg-white p-3",
        input:
          "w-full rounded-md border border-neutral-300 bg-white px-2 py-1.5 text-sm",
        button:
          "flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 text-xs text-neutral-700 hover:bg-neutral-100 disabled:cursor-not-allowed disabled:opacity-50",
        quote:
          "mt-2 border-l-2 border-neutral-300 pl-3 text-sm italic text-neutral-600",
      };
}

/** Full-pane view of due, upcoming, needs-review and later bill reminders. */
export function UpcomingPanel({
  groups,
  loading,
  error,
  theme,
  onAct,
  onClose,
}: UpcomingPanelProps) {
  const dark = isDarkTheme(theme);
  const palette = paletteFor(dark);
  // Later counts too (#146): a panel whose only reminders are far off is not
  // empty, so it must not claim "No upcoming bills".
  const total =
    groups.due.length +
    groups.upcoming.length +
    groups.needsReview.length +
    groups.later.length;

  return (
    <div
      className={
        dark
          ? "flex h-full flex-col overflow-y-auto bg-neutral-950 p-6 text-neutral-100"
          : "flex h-full flex-col overflow-y-auto bg-white p-6 text-neutral-900"
      }
    >
      <div className="mb-4 flex items-center justify-between">
        <h1 className="text-lg font-semibold">Upcoming</h1>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close upcoming"
          className={
            dark
              ? "rounded-md p-1.5 text-neutral-400 hover:bg-neutral-800"
              : "rounded-md p-1.5 text-neutral-500 hover:bg-neutral-100"
          }
        >
          <X size={18} />
        </button>
      </div>

      {/* role="alert" so a failed poll is announced, not just painted red. */}
      {error && (
        <p role="alert" className="mb-4 text-sm text-red-600">
          {error}
        </p>
      )}
      {loading && total === 0 && (
        <p className={`text-sm ${palette.muted}`}>Loading reminders…</p>
      )}
      {/* Not shown after a failed load: "no bills" would be an unverified claim. */}
      {!loading && !error && total === 0 && (
        <p className={`text-sm ${palette.muted}`}>
          No upcoming bills. Connect Gmail in Settings to get reminders.
        </p>
      )}

      {total > 0 && (
        <div className="space-y-6">
          <ReminderGroup
            title="Due"
            emptyHint="Nothing due."
            kind="confirmed"
            reminders={groups.due}
            palette={palette}
            onAct={onAct}
          />
          <ReminderGroup
            title="Upcoming"
            emptyHint="Nothing in the next 30 days."
            kind="confirmed"
            reminders={groups.upcoming}
            palette={palette}
            onAct={onAct}
          />
          <ReminderGroup
            title="Needs your check"
            emptyHint="Nothing to check."
            kind="review"
            reminders={groups.needsReview}
            palette={palette}
            onAct={onAct}
          />
          <LaterGroup
            reminders={groups.later}
            palette={palette}
            onAct={onAct}
          />
        </div>
      )}
    </div>
  );
}

/** Props for {@link ReminderGroup}. */
interface ReminderGroupProps {
  /** Heading text; also the list's accessible name. */
  title: string;
  /** Shown instead of the list when the group is empty. */
  emptyHint: string;
  kind: ItemKind;
  reminders: Reminder[];
  palette: Palette;
  onAct: ActHandler;
}

/** One titled group: heading with count, then a list of items or a hint. */
function ReminderGroup({
  title,
  emptyHint,
  kind,
  reminders,
  palette,
  onAct,
}: ReminderGroupProps) {
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold">
        {title} ({reminders.length})
      </h2>
      {reminders.length === 0 ? (
        <p className={`text-sm ${palette.muted}`}>{emptyHint}</p>
      ) : (
        <ul aria-label={title} className="space-y-2">
          {reminders.map((reminder) => (
            <ReminderItem
              key={reminder.id}
              reminder={reminder}
              kind={kind}
              palette={palette}
              onAct={onAct}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

/** Props for {@link LaterGroup}. */
interface LaterGroupProps {
  /** Confirmed reminders due beyond the 30-day horizon, by due date. */
  reminders: Reminder[];
  palette: Palette;
  onAct: ActHandler;
}

/**
 * Collapsed "Later (n)" section for confirmed reminders due beyond 30 days
 * (#146). Renders nothing when there are none — unlike the three main groups
 * it has no empty hint, because "nothing later" is not worth a line.
 *
 * The heading wraps the toggle button (the WAI-ARIA disclosure pattern), so
 * the count is announced as a heading like the other groups and the button
 * carries `aria-expanded` / `aria-controls`.
 */
function LaterGroup({ reminders, palette, onAct }: LaterGroupProps) {
  // Local, not lifted: it resets to collapsed whenever the panel is reopened,
  // which is the default the issue asks for.
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (reminders.length === 0) return null;

  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold">
        <button
          type="button"
          aria-expanded={open}
          // Only while expanded: the list is unmounted when collapsed, and
          // aria-controls must not point at an id that is not in the page.
          aria-controls={open ? listId : undefined}
          onClick={() => setOpen((prev) => !prev)}
          className="flex items-center gap-1 text-sm font-semibold hover:underline"
        >
          <Chevron size={14} aria-hidden="true" />
          Later ({reminders.length})
        </button>
      </h2>
      {open && (
        <ul id={listId} aria-label="Later" className="space-y-2">
          {reminders.map((reminder) => (
            <ReminderItem
              key={reminder.id}
              reminder={reminder}
              // Same buttons as Upcoming: these are confirmed reminders.
              kind="confirmed"
              palette={palette}
              onAct={onAct}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

/** Props for {@link ReminderItem}. */
interface ReminderItemProps {
  reminder: Reminder;
  kind: ItemKind;
  palette: Palette;
  onAct: ActHandler;
}

/** One reminder: what is owed, why we think so (evidence + source), actions. */
function ReminderItem({ reminder, kind, palette, onAct }: ReminderItemProps) {
  // `busy` covers the PATCH round trip: buttons disable so a double click
  // can't send the same transition twice (the second would be a 409).
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const name = reminderName(reminder);

  async function run(req: ReminderUpdateRequest): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    try {
      return await onAct(reminder.id, req);
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className={palette.card}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">
          {reminder.payee ?? "Unknown payee"}
        </span>
        <span className="text-sm">{formatAmount(reminder)}</span>
        {reminder.is_autopay && (
          <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-medium text-emerald-800">
            autopay
          </span>
        )}
        {reminder.overdue && (
          <span className="rounded-full bg-red-100 px-2 py-0.5 text-[11px] font-medium text-red-700">
            overdue
          </span>
        )}
      </div>
      <p className={`text-xs ${palette.muted}`}>
        Due <time dateTime={reminder.due_date}>{formatDueDate(reminder.due_date)}</time>
        {reminder.snooze_until && (
          <>
            {" · "}
            <span>
              snoozed until{" "}
              {new Date(reminder.snooze_until).toLocaleString(undefined, {
                dateStyle: "medium",
                timeStyle: "short",
              })}
            </span>
          </>
        )}
      </p>

      {/* The citation: verbatim sentence from the email + where it came from. */}
      <blockquote className={palette.quote}>
        <p>{reminder.evidence}</p>
      </blockquote>
      <p className={`mt-1 text-xs ${palette.muted}`}>
        From <span>{reminder.sender}</span> · <span>{reminder.subject}</span> ·
        received{" "}
        <time dateTime={reminder.received_at}>
          {new Date(reminder.received_at).toLocaleDateString()}
        </time>
        {" · "}
        <a
          href={gmailMessageUrl(reminder.gmail_message_id)}
          // New tab, and noopener/noreferrer so Gmail gets neither a handle
          // on this window nor this app's URL.
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-emerald-600 hover:underline"
        >
          Open in Gmail <ExternalLink size={12} aria-hidden="true" />
        </a>
      </p>

      {editing ? (
        <EditForm
          reminder={reminder}
          busy={busy}
          palette={palette}
          onSave={run}
          onClose={() => setEditing(false)}
        />
      ) : (
        <div className="mt-3 flex flex-wrap gap-2">
          {kind === "review" ? (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={() => void run({ action: "confirm" })}
                aria-label={`Confirm ${name}`}
                className={palette.button}
              >
                <Check size={14} aria-hidden="true" /> Confirm
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setEditing(true)}
                aria-label={`Edit ${name}`}
                className={palette.button}
              >
                <Pencil size={14} aria-hidden="true" /> Edit
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={() => void run({ action: "done" })}
                aria-label={`Mark ${name} done`}
                className={palette.button}
              >
                <Check size={14} aria-hidden="true" /> Done
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void run({ action: "snooze", snooze_until: snoozeUntil() })
                }
                aria-label={`Snooze ${name} 1 day`}
                className={palette.button}
              >
                <Clock size={14} aria-hidden="true" /> Snooze 1 day
              </button>
            </>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => void run({ action: "dismiss" })}
            aria-label={`Dismiss ${name}`}
            className={palette.button}
          >
            <X size={14} aria-hidden="true" /> Dismiss
          </button>
        </div>
      )}
    </li>
  );
}

/** Props for {@link EditForm}. */
interface EditFormProps {
  reminder: Reminder;
  /** True while the save is in flight. */
  busy: boolean;
  palette: Palette;
  /** Send the edit; resolves `true` when the backend accepted it. */
  onSave: (req: ReminderUpdateRequest) => Promise<boolean>;
  onClose: () => void;
}

/** Inline correction form for a review item's payee, amount, currency, due date. */
function EditForm({ reminder, busy, palette, onSave, onClose }: EditFormProps) {
  const [draft, setDraft] = useState<EditDraft>(() =>
    draftFromReminder(reminder),
  );

  /** Update one field of the draft from its input. */
  function field(key: keyof EditDraft) {
    return (event: React.ChangeEvent<HTMLInputElement>) =>
      setDraft((prev) => ({ ...prev, [key]: event.target.value }));
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const request = buildEditRequest(reminder, draft);
    // Nothing changed: an empty edit is a 422, so just close.
    if (!request) {
      onClose();
      return;
    }
    // On rejection the form stays open so the typed values aren't lost;
    // the reason arrives as a toast from `useReminders`.
    if (await onSave(request)) onClose();
  }

  return (
    <form onSubmit={handleSubmit} className="mt-3 space-y-2">
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs">
          <span className={palette.muted}>Payee</span>
          <input
            type="text"
            value={draft.payee}
            onChange={field("payee")}
            className={palette.input}
          />
        </label>
        <label className="text-xs">
          <span className={palette.muted}>Amount</span>
          <input
            type="text"
            inputMode="decimal"
            value={draft.amount}
            onChange={field("amount")}
            className={palette.input}
          />
        </label>
        <label className="text-xs">
          <span className={palette.muted}>Currency</span>
          <input
            type="text"
            maxLength={3}
            value={draft.currency}
            onChange={field("currency")}
            className={palette.input}
          />
        </label>
        <label className="text-xs">
          <span className={palette.muted}>Due date</span>
          <input
            type="date"
            value={draft.dueDate}
            onChange={field("dueDate")}
            className={palette.input}
          />
        </label>
      </div>
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-neutral-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          Save changes
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={onClose}
          className={palette.button}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
