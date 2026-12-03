/**
 * Settings-page Gmail card: connect, status, sync now, disconnect & delete (#82).
 *
 * A small container — all requests and polling live in `hooks/useGmail.ts`;
 * this file only decides what to show for each state:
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
 */
import { useState } from "react";
import { AlertTriangle, Link2, Loader2, Mail, RefreshCw, Trash2 } from "lucide-react";
import type { GmailStatus } from "../api/client";
import { useGmail } from "../hooks/useGmail";
import type { GmailToast } from "../hooks/useGmail";

/** Props for {@link GmailCard}. */
export interface GmailCardProps {
  /** Render the dark-theme palette. */
  dark: boolean;
  /** Shell toast callback (`useToasts().pushToast`). */
  onToast: GmailToast;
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

const PRIMARY_BUTTON =
  "flex items-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50";
const DANGER_BUTTON =
  "flex items-center gap-2 rounded-md border border-red-300 px-3 py-2 text-sm text-red-700 hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50";

/** Confirm dialog stating exactly what "Disconnect & delete" removes. */
function ConfirmDisconnect({
  dark,
  busy,
  onCancel,
  onConfirm,
}: {
  dark: boolean;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div className="fixed inset-0 z-20 flex items-center justify-center bg-neutral-950/35 px-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="gmail-disconnect-title"
        onKeyDown={(event) => event.key === "Escape" && onCancel()}
        className={
          dark
            ? "w-full max-w-md rounded-lg border border-neutral-800 bg-neutral-900 p-5 text-neutral-200 shadow-xl"
            : "w-full max-w-md rounded-lg border border-neutral-200 bg-white p-5 text-neutral-700 shadow-xl"
        }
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
        <p className={dark ? "mt-3 text-xs text-neutral-400" : "mt-3 text-xs text-neutral-500"}>
          Your documents, chats and wiki are not affected. Reconnecting later
          starts a fresh sync.
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            autoFocus
            className={
              dark
                ? "rounded-md border border-neutral-700 px-3 py-2 text-sm hover:bg-neutral-800"
                : "rounded-md border border-neutral-300 px-3 py-2 text-sm hover:bg-neutral-100"
            }
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={busy}
            className="flex items-center gap-2 rounded-md bg-red-700 px-3 py-2 text-sm text-white hover:bg-red-800 disabled:opacity-50"
          >
            {busy ? <Loader2 size={15} className="animate-spin" /> : <Trash2 size={15} />}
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
    <div role="alert" className="space-y-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
      <p className="flex items-start gap-2">
        <AlertTriangle size={16} className="mt-0.5 shrink-0" />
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
        className="flex items-center gap-2 rounded-md bg-amber-600 px-3 py-2 text-sm font-medium text-white hover:bg-amber-700 disabled:opacity-50"
      >
        {busy ? <Loader2 size={15} className="animate-spin" /> : <Link2 size={15} />}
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
function StatusRows({ status, dark }: { status: GmailStatus; dark: boolean }) {
  const { last_error: lastError, status: syncStatus } = status.sync;
  const showFailure =
    status.reason !== "not_connected" &&
    syncStatus === "error" &&
    lastError !== null &&
    lastError !== "reauth_required";
  const strong = dark ? "font-medium text-neutral-100" : "font-medium text-neutral-800";
  return (
    <div className={dark ? "space-y-1 text-xs text-neutral-300" : "space-y-1 text-xs text-neutral-600"}>
      <div className="flex justify-between gap-3">
        <span>Connection</span>
        <span className={strong}>{connectionLabel(status)}</span>
      </div>
      <div className="flex justify-between gap-3">
        <span>Last sync</span>
        <span className={strong}>{lastSyncLabel(status)}</span>
      </div>
      {showFailure && <p className="text-red-700">Last sync failed: {lastError}</p>}
    </div>
  );
}

/** The Gmail section of the Settings page. */
export function GmailCard({ dark, onToast }: GmailCardProps) {
  const gmail = useGmail(onToast);
  const [confirming, setConfirming] = useState(false);
  const { status, busy } = gmail;
  const muted = dark ? "text-xs text-neutral-400" : "text-xs text-neutral-500";
  const reauth = status?.reason === "reauth_required";
  const hasData = status !== null && (status.connected || reauth || status.sync.history_id_present);
  const syncing = busy === "sync" || status?.sync.is_syncing === true;

  async function confirmDisconnect() {
    await gmail.disconnect();
    setConfirming(false);
  }

  return (
    <div className={dark ? "space-y-4 rounded-xl border border-neutral-800 bg-neutral-900 p-5" : "space-y-4 rounded-xl border border-neutral-200 bg-neutral-50 p-5"}>
      <div>
        <h3 className={dark ? "flex items-center gap-2 text-sm font-medium text-neutral-100" : "flex items-center gap-2 text-sm font-medium text-neutral-800"}>
          <Mail size={16} />
          Gmail
        </h3>
        <p className={muted}>
          Read-only access. Bills are read on this machine by the local model;
          email bodies are never stored.
        </p>
      </div>

      {gmail.disabled && (
        <p className={muted}>
          Gmail is off. Set <code>GMAIL_ENABLED=true</code> in the backend
          environment and restart it to connect.
        </p>
      )}
      {!gmail.disabled && status === null && !gmail.error && <p className={muted}>Checking Gmail…</p>}
      {reauth && <ReconnectAlert busy={busy === "connect"} onReconnect={() => void gmail.connect()} />}
      {status && <StatusRows status={status} dark={dark} />}

      {status && (
        <div className="flex flex-wrap gap-2">
          {status.reason === "not_connected" && (
            <button type="button" onClick={() => void gmail.connect()} disabled={busy !== null} className={PRIMARY_BUTTON}>
              {busy === "connect" ? <Loader2 size={15} className="animate-spin" /> : <Link2 size={15} />}
              Connect Gmail
            </button>
          )}
          {status.connected && (
            <button type="button" onClick={() => void gmail.syncNow()} disabled={busy !== null || syncing} className={PRIMARY_BUTTON}>
              <RefreshCw size={15} className={syncing ? "animate-spin" : undefined} />
              {syncing ? "Syncing…" : "Sync now"}
            </button>
          )}
          {hasData && (
            <button type="button" onClick={() => setConfirming(true)} disabled={busy !== null} className={DANGER_BUTTON}>
              <Trash2 size={15} />
              Disconnect & delete Gmail data
            </button>
          )}
        </div>
      )}

      {gmail.error && <p className="text-sm text-red-700">{gmail.error}</p>}
      {confirming && (
        <ConfirmDisconnect
          dark={dark}
          busy={busy === "disconnect"}
          onCancel={() => setConfirming(false)}
          onConfirm={() => void confirmDisconnect()}
        />
      )}
    </div>
  );
}
