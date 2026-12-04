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
 * - **The OAuth tab is opened synchronously** inside the click (popup
 *   blockers), *without* `noopener` — that flag makes `window.open` return
 *   `null`, so the URL could never be set — and then `opener` is cut by hand
 *   so the Google tab cannot script this one.
 * - Results surface as toasts through the shell's `useToasts`, the same
 *   stack the Sources panel uses.
 */
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { GmailDisconnectResponse, GmailStatus } from "../api/client";
import type { Toast } from "./useToasts";
import { startSequentialPolling } from "../polling";

/** How often to re-probe Gmail status while the Settings page is open. */
const GMAIL_STATUS_INTERVAL_MS = 30_000;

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

/** Normalise unknown errors to a user-facing message with a fallback. */
function gmailErrorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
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
 */
export function useGmail(onToast: GmailToast): UseGmailResult {
  const [status, setStatus] = useState<GmailStatus | null>(null);
  const [disabled, setDisabled] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<GmailBusy>(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.gmailStatus());
      setDisabled(false);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setDisabled(true);
        setStatus(null);
        return;
      }
      setError(gmailErrorMessage(err, "Gmail status unavailable"));
    }
  }, []);

  useEffect(() => {
    const stopPolling = startSequentialPolling(refresh, GMAIL_STATUS_INTERVAL_MS);
    const onFocus = () => void refresh();
    window.addEventListener("focus", onFocus);
    return () => {
      stopPolling();
      window.removeEventListener("focus", onFocus);
    };
  }, [refresh]);

  async function connect() {
    // Synchronous open inside the click handler; see the module docstring.
    const popup = window.open("about:blank", "_blank");
    if (!popup) {
      setError("Popup blocker blocked the Gmail connection window.");
      return;
    }
    popup.opener = null;
    setBusy("connect");
    setError(null);
    try {
      const { authorization_url } = await api.gmailAuthUrl();
      popup.location.href = authorization_url;
    } catch (err) {
      popup.close();
      setError(gmailErrorMessage(err, "Gmail connection failed"));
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
        onToast(gmailErrorMessage(err, "Gmail sync failed to start"), "error");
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
      onToast(gmailErrorMessage(err, "Gmail disconnect failed"), "error");
    } finally {
      setBusy(null);
      await refresh();
    }
  }

  return { status, disabled, error, busy, connect, syncNow, disconnect };
}
