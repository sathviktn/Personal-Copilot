/**
 * Lightweight modal for the Google Drive connect/upload flow.
 *
 * Purely presentational — all state and side effects live in
 * `hooks/useGoogleDrive.ts`. The modal surfaces two states:
 *   - not connected: explain what is missing and let the user start OAuth
 *   - connected: collect a Drive folder ID and start ingestion
 */
import { Link2, Loader2, UploadCloud, XCircle } from "lucide-react";
import type { GoogleDriveStatus } from "../api/client";
import { isDarkTheme } from "../theme";
import type { ThemeMode } from "./SettingsPage";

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
  /** Active UI theme. */
  theme: ThemeMode;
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
  theme,
}: GoogleDriveModalProps) {
  if (!open) return null;

  const connected = status?.connected === true;
  const dark = isDarkTheme(theme);

  return (
    <div className="fixed inset-0 z-20 flex items-center justify-center bg-neutral-950/35 px-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="google-drive-modal-title"
        className={
          dark
            ? "w-full max-w-md rounded-lg border border-neutral-800 bg-neutral-900 p-5 shadow-xl"
            : "w-full max-w-md rounded-lg border border-neutral-200 bg-white p-5 shadow-xl"
        }
      >
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <h2
              id="google-drive-modal-title"
              className={
                dark
                  ? "text-base font-semibold text-neutral-100"
                  : "text-base font-semibold text-neutral-900"
              }
            >
              Upload Google Drive
            </h2>
            <p className={dark ? "mt-1 text-sm text-neutral-400" : "mt-1 text-sm text-neutral-500"}>
              {connected
                ? "Choose a Google Drive folder ID to add files from Drive."
                : "Connect Google Drive before adding files from Drive."}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className={
              dark
                ? "rounded-md p-1 text-neutral-400 hover:bg-neutral-800"
                : "rounded-md p-1 text-neutral-500 hover:bg-neutral-100"
            }
            aria-label="Close Google Drive dialog"
          >
            <XCircle size={18} />
          </button>
        </div>

        <div className="space-y-3">
          <div
            className={
              dark
                ? "rounded-md border border-neutral-800 bg-neutral-800 px-3 py-2 text-xs text-neutral-300"
                : "rounded-md border border-neutral-200 bg-neutral-50 px-3 py-2 text-xs text-neutral-600"
            }
          >
            <div className="flex items-center justify-between gap-3">
              <span>Connection</span>
              <span className={dark ? "font-medium text-neutral-100" : "font-medium text-neutral-800"}>
                {connected ? "Connected" : "Not connected"}
              </span>
            </div>
            {status?.token_path && (
              <div className={dark ? "mt-1 truncate text-[11px] text-neutral-400" : "mt-1 truncate text-[11px] text-neutral-500"}>
                Token path: {status.token_path}
              </div>
            )}
          </div>

          {!connected ? (
            <div className="space-y-3">
              <p className={dark ? "text-sm text-neutral-300" : "text-sm text-neutral-600"}>
                The OAuth screen opens in a new browser tab. If this fails, the
                backend usually has missing `GOOGLE_CLIENT_ID`,
                `GOOGLE_CLIENT_SECRET`, or `GOOGLE_REDIRECT_URI` values.
              </p>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={onConnect}
                  disabled={busy !== null}
                  className="flex flex-1 items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {busy === "connect" ? (
                    <Loader2 size={15} className="animate-spin" />
                  ) : (
                    <Link2 size={15} />
                  )}
                  Connect Google Drive
                </button>
                <button
                  type="button"
                  onClick={onRefresh}
                  disabled={busy !== null}
                  className={
                    dark
                      ? "rounded-md border border-neutral-700 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                      : "rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
                  }
                >
                  Refresh
                </button>
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <label className={dark ? "block text-sm text-neutral-200" : "block text-sm text-neutral-700"}>
                <span className="mb-1 block">Folder ID</span>
                <input
                  type="text"
                  value={folderId}
                  onChange={(event) => onFolderIdChange(event.target.value)}
                  placeholder="root"
                  className={
                    dark
                      ? "w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 outline-none focus:border-neutral-500"
                      : "w-full rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-800 outline-none focus:border-neutral-500"
                  }
                />
              </label>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={onUpload}
                  disabled={busy !== null}
                  className="flex flex-1 items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {busy === "upload" ? (
                    <Loader2 size={15} className="animate-spin" />
                  ) : (
                    <UploadCloud size={15} />
                  )}
                  Add from Google Drive
                </button>
                <button
                  type="button"
                  onClick={onRefresh}
                  disabled={busy !== null}
                  className={
                    dark
                      ? "rounded-md border border-neutral-700 px-3 py-2 text-sm text-neutral-200 hover:border-neutral-500 hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
                      : "rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50"
                  }
                >
                  Refresh
                </button>
              </div>
            </div>
          )}

          {error && <p className="text-sm text-red-700">{error}</p>}
        </div>
      </div>
    </div>
  );
}
