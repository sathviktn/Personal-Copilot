/**
 * Google Drive connect/upload hook (feature-gated).
 *
 * The whole feature sits behind `VITE_ENABLE_GOOGLE_DRIVE` — when the flag is
 * off, every callback here is a no-op and the status poll never starts, so the
 * hook can be called unconditionally from the shell without touching the
 * backend's disabled Drive endpoints.
 *
 * When enabled it owns modal visibility, connection status polling (sequential
 * to avoid overlapping probes — see `polling.ts`), the OAuth popup flow, and
 * folder-id ingestion delegated to the shared `IngestPanel` imperative handle.
 */
import { useEffect, useState } from "react";
import type { RefObject } from "react";
import { api, ApiError } from "../api/client";
import type { GoogleDriveStatus } from "../api/client";
import type { IngestPanelHandle } from "../components/IngestPanel";
import { startSequentialPolling } from "../polling";

/** Whether the Google Drive feature is compiled in for this build. */
export const GOOGLE_DRIVE_ENABLED =
  import.meta.env.VITE_ENABLE_GOOGLE_DRIVE === "true";

/** How often to re-probe Drive connection status while the app is open. */
const GOOGLE_DRIVE_STATUS_INTERVAL_MS = 30_000;

/** Normalise unknown errors to a user-facing message with a fallback. */
function driveErrorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError
    ? err.message
    : err instanceof Error
      ? err.message
      : fallback;
}

/** Narrow interface returned by `useGoogleDrive`. */
export interface UseGoogleDriveResult {
  /** Whether the connect/upload modal is visible. */
  modalOpen: boolean;
  /** Latest `/google-drive/status` payload, or null before the first probe. */
  status: GoogleDriveStatus | null;
  /** Drive folder id typed into the modal (defaults to "root"). */
  folderId: string;
  setFolderId: (value: string) => void;
  /** Which action is in flight, if any — disables the modal buttons. */
  busy: "connect" | "upload" | null;
  /** Last connection/upload/status error, or null. */
  error: string | null;
  /** Open the modal and refresh connection status. */
  openModal: () => Promise<void>;
  /** Close the modal without touching status. */
  closeModal: () => void;
  /** Re-probe connection status on demand. */
  refreshStatus: () => Promise<void>;
  /** Start the OAuth flow in a new tab. */
  connect: () => Promise<void>;
  /** Ingest the configured Drive folder via the shared IngestPanel. */
  upload: () => Promise<void>;
}

/**
 * Own Google Drive modal, status polling, OAuth connect, and folder upload.
 *
 * Args:
 *   ingestPanelRef: Imperative handle of the shared `IngestPanel`, used to
 *     run the actual Drive ingestion so progress reporting stays in one place.
 *   onUploadStart: Shell callback fired when an upload begins — used to close
 *     any open upload menus behind the modal.
 */
export function useGoogleDrive(
  ingestPanelRef: RefObject<IngestPanelHandle | null>,
  onUploadStart: () => void,
): UseGoogleDriveResult {
  const [modalOpen, setModalOpen] = useState(false);
  const [folderId, setFolderId] = useState("root");
  const [status, setStatus] = useState<GoogleDriveStatus | null>(null);
  const [busy, setBusy] = useState<"connect" | "upload" | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Background status poll — sequential so a slow backend never stacks probes.
  useEffect(() => {
    if (!GOOGLE_DRIVE_ENABLED) return;
    let cancelled = false;
    async function refresh() {
      try {
        const next = await api.googleDriveStatus();
        if (!cancelled) {
          setStatus(next);
          setError(null);
        }
      } catch (err) {
        if (!cancelled) {
          setError(driveErrorMessage(err, "Google Drive status unavailable"));
        }
      }
    }
    const stopPolling = startSequentialPolling(
      refresh,
      GOOGLE_DRIVE_STATUS_INTERVAL_MS,
    );
    return () => {
      cancelled = true;
      stopPolling();
    };
  }, []);

  async function refreshStatus() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    try {
      const next = await api.googleDriveStatus();
      setStatus(next);
      setError(null);
    } catch (err) {
      setError(driveErrorMessage(err, "Google Drive status unavailable"));
    }
  }

  async function upload() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    const trimmed = folderId.trim() || "root";
    setBusy("upload");
    setError(null);
    onUploadStart();
    try {
      await ingestPanelRef.current?.ingestGoogleDrive(trimmed);
      setModalOpen(false);
    } catch (err) {
      setError(driveErrorMessage(err, "Google Drive upload failed"));
    } finally {
      setBusy(null);
    }
  }

  async function connect() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    // Open the popup synchronously inside the click handler; opening it after
    // the awaited auth-url fetch would trip popup blockers.
    const popup = window.open("about:blank", "_blank", "noopener,noreferrer");
    if (!popup) {
      setError("Popup blocker blocked the connection window.");
      return;
    }
    setBusy("connect");
    setError(null);
    try {
      const { authorization_url } = await api.googleDriveAuthUrl();
      popup.location.href = authorization_url;
    } catch (err) {
      popup.close();
      setError(driveErrorMessage(err, "Google Drive connection failed"));
    } finally {
      setBusy(null);
    }
  }

  async function openModal() {
    if (!GOOGLE_DRIVE_ENABLED) return;
    setModalOpen(true);
    await refreshStatus();
  }

  return {
    modalOpen,
    status,
    folderId,
    setFolderId,
    busy,
    error,
    openModal,
    closeModal: () => setModalOpen(false),
    refreshStatus,
    connect,
    upload,
  };
}
