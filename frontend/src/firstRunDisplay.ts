/**
 * Pure helpers for the first-run guide (#207).
 *
 * Kept out of the component so each rule is a plain function with its own
 * tests:
 *
 * - `readinessRows` turns `/health` into the four rows of step 1
 *   (database, Ollama, embedding model, chat model). A row is `ready`,
 *   `not_ready` with the one command that fixes it, or `checking` when the
 *   answer is not known yet. Unknown is never reported as missing: a model
 *   can't be checked while Ollama is down, and an older backend without the
 *   `models` field simply leaves those rows unknown.
 *   With another chat provider (ADR-011) the chat row comes from
 *   `/health`'s `chat` object instead and never offers an `ollama` command.
 * - `ingestProgressLine` is the one-line indexing state for step 2. The
 *   full per-file progress stays in the Artifacts pane's `IngestPanel`;
 *   the guide only mirrors its status.
 * - `examplePrompts` are neutral starter questions for step 3. They fill
 *   the composer and are never answered by the UI itself.
 *
 * The fix commands name the repo's own Makefile targets (`make dev-postgres`,
 * `make dev-be`) and the Ollama CLI, the same commands the README uses.
 */
import type {
  ChatStatus,
  HealthResponse,
  IngestStatus,
  KnowledgeFile,
  ModelStatus,
} from "./api/client";
import { basename } from "./text";

/** State of one readiness row. */
export type ReadinessState = "ready" | "not_ready" | "checking";

/** One row of step 1. */
export interface ReadinessRow {
  id: "database" | "ollama" | "embedding" | "chat";
  /** What is being checked, e.g. "Database". */
  label: string;
  state: ReadinessState;
  /** Short status word for the row, e.g. "Running" / "Not pulled". */
  status: string;
  /** One plain sentence about the current state. */
  detail: string;
  /** The command that fixes a `not_ready` row; null otherwise. */
  command: string | null;
}

/** Row for a dependency we can't judge yet. */
function checkingRow(
  id: ReadinessRow["id"],
  label: string,
  detail: string,
): ReadinessRow {
  return { id, label, state: "checking", status: "Not checked yet", detail, command: null };
}

/** Row for one configured model, from `health.models`. */
function modelRow(
  id: "embedding" | "chat",
  label: string,
  model: ModelStatus | undefined,
  ollamaUp: boolean,
): ReadinessRow {
  if (!ollamaUp) return checkingRow(id, label, "Waiting for Ollama to start.");
  // Older backends don't report models; present === null means "couldn't ask".
  if (!model || model.present === null) return checkingRow(id, label, "Could not check this model yet.");
  if (model.present) {
    return { id, label, state: "ready", status: "Pulled", detail: `${model.name} is on this machine.`, command: null };
  }
  return {
    id,
    label,
    state: "not_ready",
    status: "Not pulled",
    detail: `${model.name} has not been downloaded yet. Pull it once:`,
    command: `ollama pull ${model.name}`,
  };
}

/**
 * Chat row for a provider other than Ollama (ADR-011). It is not gated on
 * Ollama, which serves only embeddings then, and offers no `ollama pull`.
 */
function otherProviderChatRow(chat: ChatStatus): ReadinessRow {
  const base = { id: "chat" as const, label: "Chat model", command: null };
  if (chat.model_present === null) {
    return { ...base, state: "checking", status: "Could not check", detail: "Could not check: the chat server lists no models." };
  }
  if (chat.model_present) {
    return { ...base, state: "ready", status: "Found", detail: `Provider reachable, model found: ${chat.model}.` };
  }
  return { ...base, state: "not_ready", status: "Not found", detail: `Model ${chat.model} not found on the server.` };
}

/**
 * Turn `/health` into the four readiness rows of step 1.
 *
 * Args:
 *   health: The latest `/health` body; `null` before the first answer.
 *     `useHealth` reports a failed probe as `status: "down"`, which means
 *     the backend itself is unreachable.
 *
 * Returns:
 *   Database, Ollama, embedding model and chat model rows, in that order.
 */
export function readinessRows(health: HealthResponse | null): ReadinessRow[] {
  if (health === null) {
    return [
      checkingRow("database", "Database", "Waiting for the first check."),
      checkingRow("ollama", "Ollama", "Waiting for the first check."),
      checkingRow("embedding", "Embedding model", "Waiting for the first check."),
      checkingRow("chat", "Chat model", "Waiting for the first check."),
    ];
  }
  if (health.status === "down") {
    // The probe never reached the API, so nothing behind it is known.
    const waiting = "Waiting for the backend.";
    return [
      {
        id: "database",
        label: "Backend",
        state: "not_ready",
        status: "Not reachable",
        detail: "The app can't reach its local backend. Start it:",
        command: "make dev-be",
      },
      checkingRow("ollama", "Ollama", waiting),
      checkingRow("embedding", "Embedding model", waiting),
      checkingRow("chat", "Chat model", waiting),
    ];
  }
  const model = (role: ModelStatus["role"]) => health.models?.find((m) => m.role === role);
  return [
    health.db
      ? { id: "database", label: "Database", state: "ready", status: "Running", detail: "Postgres is up and holds your index.", command: null }
      : { id: "database", label: "Database", state: "not_ready", status: "Not running", detail: "Postgres is not reachable. Start it:", command: "make dev-postgres" },
    health.ollama
      ? {
          id: "ollama",
          label: "Ollama",
          state: "ready",
          status: "Running",
          detail: health.ollama_version ? `Ollama ${health.ollama_version} is running.` : "Ollama is running.",
          command: null,
        }
      : { id: "ollama", label: "Ollama", state: "not_ready", status: "Not running", detail: "Ollama runs the local models. Start it:", command: "ollama serve" },
    modelRow("embedding", "Embedding model", model("embedding"), health.ollama),
    health.chat && health.chat.provider !== "ollama"
      ? otherProviderChatRow(health.chat)
      : modelRow("chat", "Chat model", model("chat"), health.ollama),
  ];
}

/** One-line state of an ingest job for step 2. */
export function ingestProgressLine(status: IngestStatus): string {
  if (status.state === "error") {
    return `Indexing stopped: ${status.error ?? "unknown error"}`;
  }
  const label = status.folder_label ?? "your files";
  return `Indexing ${label}: ${status.documents_done} of ${status.documents} files`;
}

/**
 * Starter questions for step 3: one about the whole collection and one
 * about the first indexed file (by name, so it is clearly the user's own).
 */
export function examplePrompts(files: KnowledgeFile[]): string[] {
  const first = files[0];
  return [
    "What topics do my documents cover?",
    first
      ? `Summarise the key points of ${basename(first.file_path)}`
      : "Summarise the key points of my notes",
  ];
}
