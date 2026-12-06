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
 *   - **Tone, not palette.** Colours are theme tokens; each group carries a
 *     tone (Due → warning, Needs your check → accent, others neutral) shown
 *     as a heading dot and a left bar on its cards. Amounts and dates are
 *     `tabular` so they line up down a list.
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
import { badgeClass, buttonClass, cardClass, cx, iconButtonClass, inputClass } from "./ui/styles";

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
  onAct: ActHandler;
  onClose: () => void;
}

/** Which buttons an item gets — decided by its group, not re-derived per row. */
type ItemKind = "confirmed" | "review";

/**
 * How a group marks itself: Due is the warning tone (money owed now), Needs
 * your check is the accent (an action is waiting), the rest stay neutral.
 */
type GroupTone = "warning" | "accent" | "neutral";

/** Heading dot colour per group tone (decorative; the heading text names the group). */
const GROUP_DOT: Record<GroupTone, string> = {
  warning: "bg-warning",
  accent: "bg-accent",
  neutral: "bg-border-strong",
};

/** Item card per group tone: a 2 px inset left bar in the tone colour, no extra border. */
const ITEM_CARD: Record<GroupTone, string> = {
  warning: cx(cardClass(), "p-3 shadow-[inset_2px_0_0_var(--color-warning)]"),
  accent: cx(cardClass(), "p-3 shadow-[inset_2px_0_0_var(--color-accent)]"),
  neutral: cx(cardClass(), "p-3"),
};

/** Secondary text (hints, field labels, source line). */
const MUTED = "text-text-muted";
/** Compact edit-form field; `inputClass()` is roomier than this dense card needs. */
const FIELD_INPUT = cx(inputClass(), "px-2 py-1.5");
/** Row action buttons (Done, Snooze, Dismiss, Confirm, Edit, Cancel). */
const ACTION_BUTTON = buttonClass("secondary", "sm");
/** The quoted evidence sentence from the email. */
const QUOTE = "mt-2 border-l-2 border-border-strong pl-3 text-sm italic text-text-muted";

/** Full-pane view of due, upcoming, needs-review and later bill reminders. */
export function UpcomingPanel({
  groups,
  loading,
  error,
  onAct,
  onClose,
}: UpcomingPanelProps) {
  // Later counts too (#146): a panel whose only reminders are far off is not
  // empty, so it must not claim "No upcoming bills".
  const total =
    groups.due.length +
    groups.upcoming.length +
    groups.needsReview.length +
    groups.later.length;

  return (
    <div className="flex h-full flex-col overflow-y-auto bg-surface p-6 text-text">
      <div className="mb-4 flex items-center justify-between">
        <h1 className="text-lg font-semibold">Upcoming</h1>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close upcoming"
          className={iconButtonClass()}
        >
          <X size={16} aria-hidden="true" />
        </button>
      </div>

      {/* role="alert" so a failed poll is announced, not just painted red. */}
      {error && (
        <p role="alert" className="mb-4 text-sm text-danger">
          {error}
        </p>
      )}
      {loading && total === 0 && (
        <p className={`text-sm ${MUTED}`}>Loading reminders…</p>
      )}
      {/* Not shown after a failed load: "no bills" would be an unverified claim. */}
      {!loading && !error && total === 0 && (
        <p className={`text-sm ${MUTED}`}>
          No upcoming bills. Connect Gmail in Settings to get reminders.
        </p>
      )}

      {total > 0 && (
        <div className="space-y-6">
          <ReminderGroup
            title="Due"
            emptyHint="Nothing due."
            kind="confirmed"
            tone="warning"
            reminders={groups.due}
            onAct={onAct}
          />
          <ReminderGroup
            title="Upcoming"
            emptyHint="Nothing in the next 30 days."
            kind="confirmed"
            tone="neutral"
            reminders={groups.upcoming}
            onAct={onAct}
          />
          <ReminderGroup
            title="Needs your check"
            emptyHint="Nothing to check."
            kind="review"
            tone="accent"
            reminders={groups.needsReview}
            onAct={onAct}
          />
          <LaterGroup reminders={groups.later} onAct={onAct} />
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
  /** Colour cue for the heading dot and item cards. */
  tone: GroupTone;
  reminders: Reminder[];
  onAct: ActHandler;
}

/** One titled group: heading with count, then a list of items or a hint. */
function ReminderGroup({
  title,
  emptyHint,
  kind,
  tone,
  reminders,
  onAct,
}: ReminderGroupProps) {
  return (
    <section>
      <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-text">
        <span aria-hidden="true" className={cx("h-2 w-2 shrink-0 rounded-full", GROUP_DOT[tone])} />
        {/* One text node group so the heading name stays "Title (n)"; the count is tabular. */}
        <span className="tabular">
          {title} ({reminders.length})
        </span>
      </h2>
      {reminders.length === 0 ? (
        <p className={`text-sm ${MUTED}`}>{emptyHint}</p>
      ) : (
        <ul aria-label={title} className="space-y-2">
          {reminders.map((reminder) => (
            <ReminderItem
              key={reminder.id}
              reminder={reminder}
              kind={kind}
              tone={tone}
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
function LaterGroup({ reminders, onAct }: LaterGroupProps) {
  // Local, not lifted: it resets to collapsed whenever the panel is reopened,
  // which is the default the issue asks for.
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (reminders.length === 0) return null;

  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold text-text">
        <button
          type="button"
          aria-expanded={open}
          // Only while expanded: the list is unmounted when collapsed, and
          // aria-controls must not point at an id that is not in the page.
          aria-controls={open ? listId : undefined}
          onClick={() => setOpen((prev) => !prev)}
          className="flex items-center gap-1 rounded-sm text-sm font-semibold text-text transition-colors duration-150 hover:text-accent-text"
        >
          <Chevron size={14} className="text-text-muted" aria-hidden="true" />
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
              tone="neutral"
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
  /** The group's colour cue, drawn as the card's left bar. */
  tone: GroupTone;
  onAct: ActHandler;
}

/** One reminder: what is owed, why we think so (evidence + source), actions. */
function ReminderItem({ reminder, kind, tone, onAct }: ReminderItemProps) {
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
    <li className={ITEM_CARD[tone]}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 text-sm font-medium text-text">
          {reminder.payee ?? "Unknown payee"}
        </span>
        <span className="text-sm text-text tabular">{formatAmount(reminder)}</span>
        {reminder.is_autopay && <span className={badgeClass("success")}>autopay</span>}
        {reminder.overdue && <span className={badgeClass("danger")}>overdue</span>}
      </div>
      <p className={`text-xs ${MUTED}`}>
        Due <time dateTime={reminder.due_date} className="tabular">{formatDueDate(reminder.due_date)}</time>
        {reminder.snooze_until && (
          <>
            {" · "}
            <span className="tabular">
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
      <blockquote className={QUOTE}>
        <p>{reminder.evidence}</p>
      </blockquote>
      <p className={`mt-1 min-w-0 break-words text-xs ${MUTED}`}>
        From <span>{reminder.sender}</span> · <span>{reminder.subject}</span> ·
        received{" "}
        <time dateTime={reminder.received_at} className="tabular">
          {new Date(reminder.received_at).toLocaleDateString()}
        </time>
        {" · "}
        <a
          href={gmailMessageUrl(reminder.gmail_message_id)}
          // New tab, and noopener/noreferrer so Gmail gets neither a handle
          // on this window nor this app's URL.
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-accent-text hover:underline"
        >
          Open in Gmail <ExternalLink size={12} aria-hidden="true" />
        </a>
      </p>

      {editing ? (
        <EditForm
          reminder={reminder}
          busy={busy}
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
                className={ACTION_BUTTON}
              >
                <Check size={14} aria-hidden="true" /> Confirm
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setEditing(true)}
                aria-label={`Edit ${name}`}
                className={ACTION_BUTTON}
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
                className={ACTION_BUTTON}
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
                className={ACTION_BUTTON}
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
            className={ACTION_BUTTON}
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
  /** Send the edit; resolves `true` when the backend accepted it. */
  onSave: (req: ReminderUpdateRequest) => Promise<boolean>;
  onClose: () => void;
}

/** Inline correction form for a review item's payee, amount, currency, due date. */
function EditForm({ reminder, busy, onSave, onClose }: EditFormProps) {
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
          <span className={MUTED}>Payee</span>
          <input
            type="text"
            value={draft.payee}
            onChange={field("payee")}
            className={FIELD_INPUT}
          />
        </label>
        <label className="text-xs">
          <span className={MUTED}>Amount</span>
          <input
            type="text"
            inputMode="decimal"
            value={draft.amount}
            onChange={field("amount")}
            className={cx(FIELD_INPUT, "tabular")}
          />
        </label>
        <label className="text-xs">
          <span className={MUTED}>Currency</span>
          <input
            type="text"
            maxLength={3}
            value={draft.currency}
            onChange={field("currency")}
            className={FIELD_INPUT}
          />
        </label>
        <label className="text-xs">
          <span className={MUTED}>Due date</span>
          <input
            type="date"
            value={draft.dueDate}
            onChange={field("dueDate")}
            className={cx(FIELD_INPUT, "tabular")}
          />
        </label>
      </div>
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={busy}
          className={buttonClass("primary", "sm")}
        >
          Save changes
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={onClose}
          className={ACTION_BUTTON}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
