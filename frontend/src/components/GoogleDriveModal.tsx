/**
 * Lightweight modal for the Google Drive connect/upload flow.
 *
 * Purely presentational — all state and side effects live in
 * `hooks/useGoogleDrive.ts`. The modal surfaces two states:
 *   - not connected: explain what is missing and let the user start OAuth
 *   - connected: collect a Drive folder ID and start ingestion
 *
 * Backdrop and panel use the shared dialog recipes (`ui/styles.ts`); colours
 * are theme tokens, so nothing here branches on the theme.
 */
import { Link2, Loader2, UploadCloud, XCircle } from "lucide-react";
import type { GoogleDriveStatus } from "../api/client";
import { buttonClass, cx, dialogBackdropClass, dialogPanelClass, iconButtonClass, inputClass } from "./ui/styles";

/** Props for {@link GoogleDriveModal}. */
export interface GoogleDriveModalProps {
  /** Whether the modal is rendered at all. */
  open: boolean;
  /** Latest connection status, or null before the first probe. */
  status: GoogleDriveStatus | null;
  /** Controlled Drive folder-id input value. */
  folderId: string;
  /** Which action is in flight — disables the action buttons. */
  busy: "connect" | "upload" | null;
  /** Last error message, or null. */
  error: string | null;
  onClose: () => void;
  onFolderIdChange: (value: string) => void;
  onConnect: () => void;
  onUpload: () => void;
  onRefresh: () => void;
}

/**
 * Lightweight modal for the Google Drive connect/upload flow.
 */
export function GoogleDriveModal({
  open,
  status,
  folderId,
  busy,
  error,
  onClose,
  onFolderIdChange,
  onConnect,
  onUpload,
  onRefresh,
}: GoogleDriveModalProps) {
  if (!open) return null;

  const connected = status?.connected === true;

  return (
    <div className={dialogBackdropClass()}>
      <div role="dialog" aria-modal="true" aria-labelledby="google-drive-modal-title" className={dialogPanelClass()}>
        <div className="mb-4 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 id="google-drive-modal-title" className="text-base font-semibold text-text">
              Upload Google Drive
            </h2>
            <p className="mt-1 text-sm text-text-muted">
              {connected
                ? "Choose a Google Drive folder ID to add files from Drive."
                : "Connect Google Drive before adding files from Drive."}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className={iconButtonClass("sm")}
            aria-label="Close Google Drive dialog"
          >
            <XCircle size={16} aria-hidden="true" />
          </button>
        </div>

        <div className="space-y-3">
          <div className="rounded-md border border-border bg-surface-sunken px-3 py-2 text-xs text-text-muted">
            <div className="flex items-center justify-between gap-3">
              <span>Connection</span>
              <span className="font-medium text-text">{connected ? "Connected" : "Not connected"}</span>
            </div>
            {status?.token_path && (
              <div className="mt-1 truncate text-[11px] text-text-muted">
                Token path: <span className="font-mono">{status.token_path}</span>
              </div>
            )}
          </div>

          {!connected ? (
            <div className="space-y-3">
              <p className="text-sm text-text-muted">
                The OAuth screen opens in a new browser tab. If this fails, the
                backend usually has missing `GOOGLE_CLIENT_ID`,
                `GOOGLE_CLIENT_SECRET`, or `GOOGLE_REDIRECT_URI` values.
              </p>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={onConnect}
                  disabled={busy !== null}
                  className={cx(buttonClass("primary"), "flex-1")}
                >
                  {busy === "connect" ? (
                    <Loader2 size={16} className="animate-spin" aria-hidden="true" />
                  ) : (
                    <Link2 size={16} aria-hidden="true" />
                  )}
                  Connect Google Drive
                </button>
                <button type="button" onClick={onRefresh} disabled={busy !== null} className={buttonClass("secondary")}>
                  Refresh
                </button>
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <label className="block text-sm text-text">
                <span className="mb-1 block">Folder ID</span>
                <input
                  type="text"
                  value={folderId}
                  onChange={(event) => onFolderIdChange(event.target.value)}
                  placeholder="root"
                  className={cx(inputClass(), "font-mono")}
                />
              </label>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={onUpload}
                  disabled={busy !== null}
                  className={cx(buttonClass("primary"), "flex-1")}
                >
                  {busy === "upload" ? (
                    <Loader2 size={16} className="animate-spin" aria-hidden="true" />
                  ) : (
                    <UploadCloud size={16} aria-hidden="true" />
                  )}
                  Add from Google Drive
                </button>
                <button type="button" onClick={onRefresh} disabled={busy !== null} className={buttonClass("secondary")}>
                  Refresh
                </button>
              </div>
            </div>
          )}

          {error && <p className="text-sm text-danger">{error}</p>}
        </div>
      </div>
    </div>
  );
}
