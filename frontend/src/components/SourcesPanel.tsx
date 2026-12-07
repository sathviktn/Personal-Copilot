/**
 * Sources dashboard: connect, monitor, refresh, and disconnect document
 * sources (local folders today; Google Drive when that flag is on).
 *
 * Distinct from the per-chat `IngestPanel`/`ArtifactPanel` flow — sources
 * here are durable and global, independent of which conversation is open,
 * and chat stays usable throughout a sync (it only ever reads whatever's
 * already indexed).
 *
 * Colours are theme tokens; each source's status is a `badgeClass` pill
 * (idle neutral, syncing accent, done success, error danger).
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
import { countOf } from "../text";
import type { BadgeTone } from "./ui/styles";
import { badgeClass, buttonClass, cardClass, cx, iconButtonClass, inputClass } from "./ui/styles";

/** Props for {@link SourcesPanel}. */
export interface SourcesPanelProps {
  sources: SourceSummary[];
  loading: boolean;
  error: string | null;
  googleDriveEnabled: boolean;
  onAdd: (
    label: string,
    source: { type: "local"; folder_path: string } | { type: "google_drive"; folder_id: string },
  ) => Promise<void>;
  onSync: (id: string) => void;
  onDelete: (id: string) => void;
  onClose: () => void;
}

/** Badge tone for each source status. */
const STATUS_TONES: Record<SourceSummary["status"], BadgeTone> = {
  idle: "neutral",
  syncing: "accent",
  done: "success",
  error: "danger",
};

/** Full-pane view for managing connected document sources. */
export function SourcesPanel({
  sources,
  loading,
  error,
  googleDriveEnabled,
  onAdd,
  onSync,
  onDelete,
  onClose,
}: SourcesPanelProps) {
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
      className="flex h-full flex-col overflow-y-auto bg-surface p-6 text-text"
    >
      <div className="mb-4 flex items-center justify-between">
        <h1 className="text-lg font-semibold">Sources</h1>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close sources"
          className={iconButtonClass("sm")}
        >
          <X size={16} aria-hidden="true" />
        </button>
      </div>

      <p className="mb-4 text-sm text-text-muted">
        Connect folders (and, when enabled, Google Drive) so this assistant
        can answer from them. Each source syncs independently in the
        background — chat still works while a sync is running, just with
        whatever is already indexed.
      </p>

      <form
        onSubmit={handleSubmit}
        className={cx(cardClass(), "mb-6 space-y-3 p-4")}
      >
        <div className="flex gap-2">
          <input
            type="text"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder="Name (e.g. Work notes)"
            className={cx(inputClass(), "min-w-0 flex-1")}
          />
          {googleDriveEnabled && (
            <select
              value={sourceType}
              onChange={(event) =>
                setSourceType(event.target.value as "local" | "google_drive")
              }
              className={cx(inputClass(), "w-auto! shrink-0")}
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
            className={cx(inputClass(), "font-mono")}
          />
        ) : (
          <input
            type="text"
            value={folderId}
            onChange={(event) => setFolderId(event.target.value)}
            placeholder="Drive folder id (or 'root')"
            className={cx(inputClass(), "font-mono")}
          />
        )}

        <button
          type="submit"
          disabled={submitting || !label.trim()}
          className={cx(buttonClass("primary"), "w-full")}
        >
          {submitting ? (
            <Loader2 size={16} className="animate-spin" aria-hidden="true" />
          ) : (
            <FolderPlus size={16} aria-hidden="true" />
          )}
          Add source
        </button>
      </form>

      {error && <p className="mb-4 text-sm text-danger">{error}</p>}

      <div className="space-y-2">
        {loading && sources.length === 0 && (
          <p className="text-sm text-text-muted">
            Loading sources…
          </p>
        )}
        {!loading && sources.length === 0 && (
          <p className="text-sm text-text-muted">
            No sources connected yet.
          </p>
        )}
        {sources.map((source) => (
          <div key={source.id} className={cx(cardClass(), "flex items-center gap-3 p-3")}>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-sm font-medium">{source.label}</span>
                <span className={cx(badgeClass(STATUS_TONES[source.status]), "tabular")}>
                  {source.status === "syncing"
                    ? `syncing… ${source.progress}%`
                    : source.status}
                </span>
              </div>
              <p className="truncate font-mono text-xs text-text-muted">
                {source.detail}
              </p>
              {source.status === "done" && (
                <p className="tabular font-mono text-xs text-text-muted">
                  {countOf(source.documents, "file")} ·{" "}
                  {source.chunks} chunks
                </p>
              )}
              {source.status === "error" && source.error && (
                <p className="text-xs text-danger">{source.error}</p>
              )}
            </div>
            <button
              type="button"
              onClick={() => onSync(source.id)}
              disabled={source.status === "syncing"}
              title="Refresh"
              aria-label={`Refresh ${source.label}`}
              className={iconButtonClass("sm")}
            >
              <RefreshCw
                size={16}
                aria-hidden="true"
                className={source.status === "syncing" ? "animate-spin" : ""}
              />
            </button>
            <button
              type="button"
              onClick={() => onDelete(source.id)}
              title="Disconnect"
              aria-label={`Disconnect ${source.label}`}
              className={cx(iconButtonClass("sm"), "hover:bg-danger-soft hover:text-danger")}
            >
              <Trash2 size={16} aria-hidden="true" />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
