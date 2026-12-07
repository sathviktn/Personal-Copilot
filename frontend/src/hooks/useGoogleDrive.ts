/**
 * Google Drive connect/upload hook (feature-gated).
 *
 * The feature follows the backend: `/health` reports `features.google_drive`
 * (#256) and the shell passes it as `enabled`. While it is false every
 * callback here is a no-op and the status poll never starts, so the hook can
 * be called unconditionally without touching the disabled Drive endpoints.
 * (Until #256 this was a second, build-time switch that could disagree with
 * the backend.)
 *
 * When enabled it owns modal visibility, connection status polling (sequential
 * to avoid overlapping probes — see `polling.ts`), the one Drive connect flow
 * (the shared popup flow in `authWindow.ts`; the sidebar's Knowledge base
 * button calls this same `connect`), and folder-id ingestion delegated to the
 * shared `IngestPanel` imperative handle.
 */
import { useEffect, useState } from "react";
import type { RefObject } from "react";
import { api } from "../api/client";
import type { GoogleDriveStatus } from "../api/client";
import { openAuthWindow, PopupBlockedError } from "../authWindow";
import type { IngestPanelHandle } from "../components/IngestPanel";
import { IDLE_POLL_INTERVAL_MS, startSequentialPolling } from "../polling";
import { errorMessage } from "../text";

/** How often to re-probe Drive connection status (the shared idle cadence). */
const GOOGLE_DRIVE_STATUS_INTERVAL_MS = IDLE_POLL_INTERVAL_MS;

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
 *   enabled: `features.google_drive` from `/health`. False: no request.
 */
export function useGoogleDrive(
  ingestPanelRef: RefObject<IngestPanelHandle | null>,
  onUploadStart: () => void,
  enabled: boolean,
): UseGoogleDriveResult {
  const [modalOpen, setModalOpen] = useState(false);
  const [folderId, setFolderId] = useState("root");
  const [status, setStatus] = useState<GoogleDriveStatus | null>(null);
  const [busy, setBusy] = useState<"connect" | "upload" | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Background status poll — sequential so a slow backend never stacks probes.
  useEffect(() => {
    if (!enabled) return;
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
          setError(errorMessage(err, "Google Drive status unavailable"));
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
  }, [enabled]);

  async function refreshStatus() {
    if (!enabled) return;
    try {
      const next = await api.googleDriveStatus();
      setStatus(next);
      setError(null);
    } catch (err) {
      setError(errorMessage(err, "Google Drive status unavailable"));
    }
  }

  async function upload() {
    if (!enabled) return;
    const trimmed = folderId.trim() || "root";
    setBusy("upload");
    setError(null);
    onUploadStart();
    try {
      await ingestPanelRef.current?.ingestGoogleDrive(trimmed);
      setModalOpen(false);
    } catch (err) {
      setError(errorMessage(err, "Google Drive upload failed"));
    } finally {
      setBusy(null);
    }
  }

  async function connect() {
    if (!enabled) return;
    setBusy("connect");
    setError(null);
    try {
      // Opens the tab before its first await, inside the click (popup blockers).
      await openAuthWindow(async () => (await api.googleDriveAuthUrl()).authorization_url);
    } catch (err) {
      setError(
        err instanceof PopupBlockedError
          ? err.message
          : errorMessage(err, "Google Drive connection failed"),
      );
    } finally {
      setBusy(null);
    }
  }

  async function openModal() {
    if (!enabled) return;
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
