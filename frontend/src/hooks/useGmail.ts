/**
 * Gmail connection, sync, and "Disconnect & delete" state for the Settings card (#82).
 *
 * Owns the `/gmail/*` calls the `GmailCard` needs. Load-bearing decisions:
 *
 * - **Disabled is a state, not an error.** Every `/gmail/*` route 404s until
 *   the backend sets `GMAIL_ENABLED=true`; a 404 status probe flips
 *   `disabled` so the card can explain how to turn Gmail on.
 * - **Status is polled sequentially** (see `polling.ts`) and re-probed when
 *   the window regains focus — the OAuth consent happens in another tab, so
 *   coming back should show "Connected" without waiting for the next tick.
 * - **Off means silent (#256).** The shell reads `features.gmail` from
 *   `/health` and passes it as `enabled`; while false the hook makes no
 *   request and adds no focus listener, and reports `disabled`.
 * - **One instance.** The shell owns the only `useGmail`; the Settings card
 *   receives it as a prop, so one status poll serves both.
 * - **The OAuth tab** goes through the shared popup flow (`authWindow.ts`).
 * - Results surface as toasts through the shell's `useToasts`, the same
 *   stack the Sources panel uses.
 */
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { GmailDisconnectResponse, GmailStatus } from "../api/client";
import { openAuthWindow, PopupBlockedError } from "../authWindow";
import type { Toast } from "./useToasts";
import { IDLE_POLL_INTERVAL_MS, startSequentialPolling } from "../polling";
import { errorMessage } from "../text";

/** How often to re-probe Gmail status (the shared idle cadence). */
const GMAIL_STATUS_INTERVAL_MS = IDLE_POLL_INTERVAL_MS;

/** Toast callback shape (matches `useToasts().pushToast`). */
export type GmailToast = (message: string, tone?: Toast["tone"]) => void;

/** Which action is in flight, if any. */
export type GmailBusy = "connect" | "sync" | "disconnect" | null;

/** Narrow interface returned by `useGmail`. */
export interface UseGmailResult {
  /** Latest `/gmail/status`, or null before the first probe / when disabled. */
  status: GmailStatus | null;
  /** The backend answered 404: Gmail is off (`GMAIL_ENABLED=false`). */
  disabled: boolean;
  /** Last status/action error, or null. */
  error: string | null;
  busy: GmailBusy;
  /** Start (or restart, for Reconnect) the OAuth flow in a new tab. */
  connect: () => Promise<void>;
  /** Trigger `POST /gmail/sync`. */
  syncNow: () => Promise<void>;
  /** `DELETE /gmail`; resolves once local data is gone and status refreshed. */
  disconnect: () => Promise<void>;
}

/** User-facing summary of a `DELETE /gmail` result, plus its toast tone. */
export function disconnectToast(
  result: GmailDisconnectResponse,
): [string, Toast["tone"]] {
  const counts = `${result.facts_deleted} bills and ${result.reminders_deleted} reminders`;
  if (result.revoke_error) {
    return [
      `Local Gmail data was deleted (${counts}), but Google could not confirm ` +
        `the access was revoked (${result.revoke_error}). Remove it at ` +
        "myaccount.google.com/permissions.",
      "error",
    ];
  }
  return [`Gmail disconnected. Deleted ${counts}.`, "success"];
}

/**
 * Own Gmail status polling and the connect / sync / disconnect actions.
 *
 * Args:
 *   onToast: Shell toast callback used to report action outcomes.
 *   enabled: `features.gmail` from `/health`. False: no request at all.
 */
export function useGmail(onToast: GmailToast, enabled = true): UseGmailResult {
  const [status, setStatus] = useState<GmailStatus | null>(null);
  const [probed404, setProbed404] = useState(false);
  const disabled = !enabled || probed404;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<GmailBusy>(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.gmailStatus());
      setProbed404(false);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setProbed404(true);
        setStatus(null);
        return;
      }
      setError(errorMessage(err, "Gmail status unavailable"));
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const stopPolling = startSequentialPolling(refresh, GMAIL_STATUS_INTERVAL_MS);
    const onFocus = () => void refresh();
    window.addEventListener("focus", onFocus);
    return () => {
      stopPolling();
      window.removeEventListener("focus", onFocus);
    };
  }, [refresh, enabled]);

  async function connect() {
    if (!enabled) return;
    setBusy("connect");
    setError(null);
    try {
      // Opens the tab before its first await, inside the click (popup blockers).
      await openAuthWindow(async () => (await api.gmailAuthUrl()).authorization_url);
    } catch (err) {
      setError(
        err instanceof PopupBlockedError
          ? "Popup blocker blocked the Gmail connection window."
          : errorMessage(err, "Gmail connection failed"),
      );
    } finally {
      setBusy(null);
    }
  }

  async function syncNow() {
    setBusy("sync");
    try {
      await api.gmailSyncNow();
      onToast("Gmail sync started", "info");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // The backend answers 409 for two "nothing started" cases; neither
        // is an error. "Not connected" (#141) only happens if the account
        // was disconnected elsewhere since the last status probe.
        const notConnected = /not connected/i.test(err.message);
        onToast(notConnected ? "Gmail is not connected" : "A Gmail sync is already running", "info");
      } else {
        onToast(errorMessage(err, "Gmail sync failed to start"), "error");
      }
    } finally {
      setBusy(null);
      await refresh();
    }
  }

  async function disconnect() {
    setBusy("disconnect");
    try {
      const [message, tone] = disconnectToast(await api.gmailDisconnect());
      onToast(message, tone);
    } catch (err) {
      onToast(errorMessage(err, "Gmail disconnect failed"), "error");
    } finally {
      setBusy(null);
      await refresh();
    }
  }

  // Off reads as "no status", whatever an earlier "on" probe returned.
  return { status: enabled ? status : null, disabled, error, busy, connect, syncNow, disconnect };
}
