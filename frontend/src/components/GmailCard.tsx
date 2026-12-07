/**
 * Settings-page Gmail card: connect, status, sync now, disconnect & delete (#82).
 *
 * Presentational — all requests and polling live in `hooks/useGmail.ts`,
 * whose one instance the shell owns and passes down (#256: the card used to
 * start a second status poll of its own). This file only decides what to
 * show for each state:
 *
 * - **disabled** (backend 404): how to turn Gmail on, and no buttons.
 * - **not connected**: a single *Connect Gmail* action, and never a
 *   "Last sync failed" line (#141).
 * - **reauth_required**: a prominent *Reconnect Gmail* alert. Google expires
 *   refresh tokens weekly while the OAuth app is in "Testing" (Phase 3
 *   decision 1); reminders already found stay visible meanwhile, which the
 *   copy says so the user isn't alarmed.
 * - **connected**: last sync time/status and *Sync now*.
 *
 * "Disconnect & delete Gmail data" is irreversible, so it opens a confirm
 * dialog that lists exactly what `DELETE /gmail` removes (ADR-009 privacy
 * table) before anything is sent.
 *
 * Colours are theme tokens (`ui/styles.ts`), so nothing here branches on the theme.
 */
import { useState } from "react";
import { AlertTriangle, Link2, Loader2, Mail, RefreshCw, Trash2 } from "lucide-react";
import type { GmailStatus } from "../api/client";
import type { UseGmailResult } from "../hooks/useGmail";
import { buttonClass, cardClass, cx, dialogBackdropClass, dialogPanelClass } from "./ui/styles";

/** Props for {@link GmailCard}. */
export interface GmailCardProps {
  /** The shell's one `useGmail` instance. */
  gmail: UseGmailResult;
}

/** Latest of the two sync timestamps, formatted for the user's locale. */
function lastSyncLabel(status: GmailStatus): string {
  const stamps = [status.sync.last_full_sync_at, status.sync.last_partial_sync_at]
    .filter((s): s is string => s !== null)
    .map((s) => new Date(s).getTime());
  return stamps.length ? new Date(Math.max(...stamps)).toLocaleString() : "Never";
}

/** Short label for the connection row. */
function connectionLabel(status: GmailStatus): string {
  if (status.connected) return "Connected";
  return status.reason === "reauth_required" ? "Needs reconnect" : "Not connected";
}

/** The card's main action (Connect / Sync now); only one is ever shown. */
const PRIMARY_BUTTON = buttonClass("primary");
/** Opens the irreversible disconnect confirmation. */
const DANGER_BUTTON = buttonClass("danger");

/** Confirm dialog stating exactly what "Disconnect & delete" removes. */
function ConfirmDisconnect({
  busy,
  onCancel,
  onConfirm,
}: {
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div className={dialogBackdropClass()}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="gmail-disconnect-title"
        onKeyDown={(event) => event.key === "Escape" && onCancel()}
        className={dialogPanelClass()}
      >
        <h2 id="gmail-disconnect-title" className="text-base font-semibold">
          Disconnect Gmail and delete its data?
        </h2>
        <p className="mt-2 text-sm">This cannot be undone. It:</p>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
          <li>Revokes this app's access to your Gmail with Google</li>
          <li>Deletes the local Gmail token file</li>
          <li>Deletes all bills and reminders found in your email</li>
          <li>Deletes the Gmail sync history (cursor and last-sync times)</li>
        </ul>
        <p className="mt-3 text-xs text-text-muted">
          Your documents, chats and wiki are not affected. Reconnecting later
          starts a fresh sync.
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            autoFocus
            className={buttonClass("secondary")}
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={busy}
            className={buttonClass("danger")}
          >
            {busy ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <Trash2 size={16} aria-hidden="true" />}
            Disconnect & delete
          </button>
        </div>
      </div>
    </div>
  );
}

/** Weekly re-auth banner with the primary Reconnect action. */
function ReconnectAlert({ busy, onReconnect }: { busy: boolean; onReconnect: () => void }) {
  return (
    <div role="alert" className="space-y-3 rounded-md border border-warning/40 bg-warning-soft p-3 text-sm text-text">
      <p className="flex items-start gap-2">
        <AlertTriangle size={16} className="mt-0.5 shrink-0 text-warning" aria-hidden="true" />
        <span>
          Google expired the Gmail connection (it does this weekly while the
          app is in Testing mode). Your existing reminders stay visible; new
          bills won't be found until you reconnect.
        </span>
      </p>
      <button
        type="button"
        onClick={onReconnect}
        disabled={busy}
        className={buttonClass("primary")}
      >
        {busy ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <Link2 size={16} aria-hidden="true" />}
        Reconnect Gmail
      </button>
    </div>
  );
}

/**
 * Connection row, last sync time, and any real sync error.
 *
 * Two states are deliberately *not* shown as "Last sync failed": a
 * `reauth_required` error (the Reconnect alert covers it) and anything
 * recorded while no account is connected (#141) — with nothing to sync
 * there is no failure, and databases written before that fix can still
 * hold the stale row.
 */
function StatusRows({ status }: { status: GmailStatus }) {
  const { last_error: lastError, status: syncStatus } = status.sync;
  const showFailure =
    status.reason !== "not_connected" &&
    syncStatus === "error" &&
    lastError !== null &&
    lastError !== "reauth_required";
  const strong = "font-medium text-text";
  return (
    <div className="space-y-1 text-xs text-text-muted">
      <div className="flex justify-between gap-3">
        <span>Connection</span>
        <span className={strong}>{connectionLabel(status)}</span>
      </div>
      <div className="flex justify-between gap-3">
        <span>Last sync</span>
        <span className={cx(strong, "tabular")}>{lastSyncLabel(status)}</span>
      </div>
      {showFailure && <p className="text-danger">Last sync failed: {lastError}</p>}
    </div>
  );
}

/** The Gmail section of the Settings page. */
export function GmailCard({ gmail }: GmailCardProps) {
  const [confirming, setConfirming] = useState(false);
  const { status, busy } = gmail;
  const muted = "text-xs text-text-muted";
  const reauth = status?.reason === "reauth_required";
  const hasData = status !== null && (status.connected || reauth || status.sync.history_id_present);
  const syncing = busy === "sync" || status?.sync.is_syncing === true;

  async function confirmDisconnect() {
    await gmail.disconnect();
    setConfirming(false);
  }

  return (
    <div className={cx(cardClass(), "space-y-4 p-5")}>
      <div>
        <h3 className="flex items-center gap-2 text-sm font-medium text-text">
          <Mail size={16} className="text-text-muted" aria-hidden="true" />
          Gmail
        </h3>
        <p className={muted}>
          Read-only access. Bills are read on this machine by the local model;
          email bodies are never stored.
        </p>
      </div>

      {gmail.disabled && (
        <p className={muted}>
          Gmail is off. Set <code className="font-mono">GMAIL_ENABLED=true</code> in the backend
          environment and restart it to connect.
        </p>
      )}
      {!gmail.disabled && status === null && !gmail.error && <p className={muted}>Checking Gmail…</p>}
      {reauth && <ReconnectAlert busy={busy === "connect"} onReconnect={() => void gmail.connect()} />}
      {status && <StatusRows status={status} />}

      {status && (
        <div className="flex flex-wrap gap-2">
          {status.reason === "not_connected" && (
            <button type="button" onClick={() => void gmail.connect()} disabled={busy !== null} className={PRIMARY_BUTTON}>
              {busy === "connect" ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <Link2 size={16} aria-hidden="true" />}
              Connect Gmail
            </button>
          )}
          {status.connected && (
            <button type="button" onClick={() => void gmail.syncNow()} disabled={busy !== null || syncing} className={PRIMARY_BUTTON}>
              <RefreshCw size={16} className={syncing ? "animate-spin" : undefined} aria-hidden="true" />
              {syncing ? "Syncing…" : "Sync now"}
            </button>
          )}
          {hasData && (
            <button type="button" onClick={() => setConfirming(true)} disabled={busy !== null} className={DANGER_BUTTON}>
              <Trash2 size={16} aria-hidden="true" />
              Disconnect & delete Gmail data
            </button>
          )}
        </div>
      )}

      {gmail.error && <p className="text-sm text-danger">{gmail.error}</p>}
      {confirming && (
        <ConfirmDisconnect
          busy={busy === "disconnect"}
          onCancel={() => setConfirming(false)}
          onConfirm={() => void confirmDisconnect()}
        />
      )}
    </div>
  );
}
