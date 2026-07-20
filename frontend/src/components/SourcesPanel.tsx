/**
 * Sources dashboard: connect, monitor, refresh, and disconnect document
 * sources (local folders today; Google Drive when that flag is on).
 *
 * Distinct from the per-chat `IngestPanel`/`ArtifactPanel` flow — sources
 * here are durable and global, independent of which conversation is open,
 * and chat stays usable throughout a sync (it only ever reads whatever's
 * already indexed).
 */
import {
  FolderPlus,
  Loader2,
  RefreshCw,
  Trash2,
  X,
} from "lucide-react";
import { useState } from "react";
import type { SourceSummary } from "../api/client";
import type { ThemeMode } from "./SettingsPage";

/** Props for {@link SourcesPanel}. */
export interface SourcesPanelProps {
  sources: SourceSummary[];
  loading: boolean;
  error: string | null;
  googleDriveEnabled: boolean;
  theme: ThemeMode;
  onAdd: (
    label: string,
    source: { type: "local"; folder_path: string } | { type: "google_drive"; folder_id: string },
  ) => Promise<void>;
  onSync: (id: string) => void;
  onDelete: (id: string) => void;
  onClose: () => void;
}

const STATUS_STYLES: Record<SourceSummary["status"], string> = {
  idle: "text-neutral-400",
  syncing: "text-blue-500",
  done: "text-emerald-600",
  error: "text-red-600",
};

/** Full-pane view for managing connected document sources. */
export function SourcesPanel({
  sources,
  loading,
  error,
  googleDriveEnabled,
  theme,
  onAdd,
  onSync,
  onDelete,
  onClose,
}: SourcesPanelProps) {
  const dark = theme === "dark";
  const [label, setLabel] = useState("");
  const [sourceType, setSourceType] = useState<"local" | "google_drive">(
    "local",
  );
  const [folderPath, setFolderPath] = useState("");
  const [folderId, setFolderId] = useState("root");
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!label.trim() || submitting) return;
    setSubmitting(true);
    try {
      await onAdd(
        label.trim(),
        sourceType === "local"
          ? { type: "local", folder_path: folderPath.trim() }
          : { type: "google_drive", folder_id: folderId.trim() || "root" },
      );
      setLabel("");
      setFolderPath("");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className={
        dark
          ? "flex h-full flex-col overflow-y-auto bg-neutral-950 p-6 text-neutral-100"
          : "flex h-full flex-col overflow-y-auto bg-white p-6 text-neutral-900"
      }
    >
      <div className="mb-4 flex items-center justify-between">
        <h1 className="text-lg font-semibold">Sources</h1>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close sources"
          className={
            dark
              ? "rounded-md p-1.5 text-neutral-400 hover:bg-neutral-800"
              : "rounded-md p-1.5 text-neutral-500 hover:bg-neutral-100"
          }
        >
          <X size={18} />
        </button>
      </div>

      <p className={dark ? "mb-4 text-sm text-neutral-400" : "mb-4 text-sm text-neutral-500"}>
        Connect folders (and, when enabled, Google Drive) so this assistant
        can answer from them. Each source syncs independently in the
        background — chat still works while a sync is running, just with
        whatever is already indexed.
      </p>

      <form
        onSubmit={handleSubmit}
        className={
          dark
            ? "mb-6 space-y-3 rounded-lg border border-neutral-800 bg-neutral-900 p-4"
            : "mb-6 space-y-3 rounded-lg border border-neutral-200 bg-neutral-50 p-4"
        }
      >
        <div className="flex gap-2">
          <input
            type="text"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder="Name (e.g. Work notes)"
            className={
              dark
                ? "flex-1 rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 placeholder:text-neutral-500"
                : "flex-1 rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm"
            }
          />
          {googleDriveEnabled && (
            <select
              value={sourceType}
              onChange={(event) =>
                setSourceType(event.target.value as "local" | "google_drive")
              }
              className={
                dark
                  ? "rounded-md border border-neutral-700 bg-neutral-950 px-2 py-2 text-sm text-neutral-100"
                  : "rounded-md border border-neutral-300 bg-white px-2 py-2 text-sm"
              }
            >
              <option value="local">Local folder</option>
              <option value="google_drive">Google Drive</option>
            </select>
          )}
        </div>

        {sourceType === "local" ? (
          <input
            type="text"
            value={folderPath}
            onChange={(event) => setFolderPath(event.target.value)}
            placeholder="Absolute folder path"
            className={
              dark
                ? "w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 placeholder:text-neutral-500"
                : "w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm"
            }
          />
        ) : (
          <input
            type="text"
            value={folderId}
            onChange={(event) => setFolderId(event.target.value)}
            placeholder="Drive folder id (or 'root')"
            className={
              dark
                ? "w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 placeholder:text-neutral-500"
                : "w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm"
            }
          />
        )}

        <button
          type="submit"
          disabled={submitting || !label.trim()}
          className="flex w-full items-center justify-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {submitting ? (
            <Loader2 size={16} className="animate-spin" />
          ) : (
            <FolderPlus size={16} />
          )}
          Add source
        </button>
      </form>

      {error && <p className="mb-4 text-sm text-red-600">{error}</p>}

      <div className="space-y-2">
        {loading && sources.length === 0 && (
          <p className={dark ? "text-sm text-neutral-500" : "text-sm text-neutral-400"}>
            Loading sources…
          </p>
        )}
        {!loading && sources.length === 0 && (
          <p className={dark ? "text-sm text-neutral-500" : "text-sm text-neutral-400"}>
            No sources connected yet.
          </p>
        )}
        {sources.map((source) => (
          <div
            key={source.id}
            className={
              dark
                ? "flex items-center gap-3 rounded-lg border border-neutral-800 bg-neutral-900 p-3"
                : "flex items-center gap-3 rounded-lg border border-neutral-200 bg-white p-3"
            }
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-sm font-medium">{source.label}</span>
                <span className={`text-xs font-medium ${STATUS_STYLES[source.status]}`}>
                  {source.status === "syncing"
                    ? `syncing… ${source.progress}%`
                    : source.status}
                </span>
              </div>
              <p className={dark ? "truncate text-xs text-neutral-500" : "truncate text-xs text-neutral-400"}>
                {source.detail}
              </p>
              {source.status === "done" && (
                <p className={dark ? "text-xs text-neutral-500" : "text-xs text-neutral-400"}>
                  {source.documents} file{source.documents === 1 ? "" : "s"} ·{" "}
                  {source.chunks} chunks
                </p>
              )}
              {source.status === "error" && source.error && (
                <p className="text-xs text-red-600">{source.error}</p>
              )}
            </div>
            <button
              type="button"
              onClick={() => onSync(source.id)}
              disabled={source.status === "syncing"}
              title="Refresh"
              aria-label={`Refresh ${source.label}`}
              className={
                dark
                  ? "rounded-md p-1.5 text-neutral-400 hover:bg-neutral-800 disabled:opacity-40"
                  : "rounded-md p-1.5 text-neutral-500 hover:bg-neutral-100 disabled:opacity-40"
              }
            >
              <RefreshCw
                size={16}
                className={source.status === "syncing" ? "animate-spin" : ""}
              />
            </button>
            <button
              type="button"
              onClick={() => onDelete(source.id)}
              title="Disconnect"
              aria-label={`Disconnect ${source.label}`}
              className={
                dark
                  ? "rounded-md p-1.5 text-neutral-400 hover:bg-neutral-800 hover:text-red-400"
                  : "rounded-md p-1.5 text-neutral-500 hover:bg-neutral-100 hover:text-red-600"
              }
            >
              <Trash2 size={16} />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
