/**
 * Pure helpers behind the first-run guide (#207): readiness rows from
 * `/health`, the indexing line, and the example prompts.
 */
import { describe, expect, it } from "vitest";
import type { HealthResponse, IngestStatus } from "./api/client";
import {
  examplePrompts,
  ingestProgressLine,
  isReady,
  readinessRows,
} from "./firstRunDisplay";

const READY: HealthResponse = {
  status: "ok",
  version: "0.7.0",
  ollama: true,
  ollama_version: "0.23.2",
  db: true,
  models: [
    { role: "embedding", name: "nomic-embed-text", present: true },
    { role: "chat", name: "qwen3:14b", present: true },
  ],
};

describe("readinessRows", () => {
  it("is four checking rows before the first probe answers", () => {
    const rows = readinessRows(null);
    expect(rows.map((r) => r.id)).toEqual(["database", "ollama", "embedding", "chat"]);
    expect(rows.every((r) => r.state === "checking")).toBe(true);
    expect(isReady(rows)).toBe(false);
  });

  it("is all ready with the model names when everything is up", () => {
    const rows = readinessRows(READY);
    expect(rows.every((r) => r.state === "ready" && r.command === null)).toBe(true);
    expect(rows[1].detail).toContain("0.23.2");
    expect(rows[2].detail).toContain("nomic-embed-text");
    expect(rows[3].detail).toContain("qwen3:14b");
    expect(isReady(rows)).toBe(true);
  });

  it("gives the fix command for each part that is down or missing", () => {
    const rows = readinessRows({
      ...READY,
      db: false,
      models: [
        { role: "embedding", name: "nomic-embed-text", present: false },
        { role: "chat", name: "qwen3:14b", present: true },
      ],
    });
    expect(rows[0]).toMatchObject({ state: "not_ready", command: "make dev-postgres" });
    expect(rows[2]).toMatchObject({
      state: "not_ready",
      command: "ollama pull nomic-embed-text",
    });
    expect(rows[3].state).toBe("ready");
    expect(isReady(rows)).toBe(false);
  });

  it("waits on Ollama for the models instead of calling them missing", () => {
    const rows = readinessRows({
      ...READY,
      ollama: false,
      ollama_version: null,
      models: [
        { role: "embedding", name: "nomic-embed-text", present: null },
        { role: "chat", name: "qwen3:14b", present: null },
      ],
    });
    expect(rows[1]).toMatchObject({ state: "not_ready", command: "ollama serve" });
    expect(rows[2]).toMatchObject({ state: "checking", command: null });
    expect(rows[2].detail).toMatch(/waiting for Ollama/i);
  });

  it("says the backend is unreachable when the probe itself failed", () => {
    const rows = readinessRows({ status: "down", version: "?", ollama: false, db: false });
    expect(rows[0]).toMatchObject({ state: "not_ready", command: "make dev-be" });
    expect(rows[0].detail).toMatch(/backend/i);
    expect(rows.slice(1).every((r) => r.state === "checking")).toBe(true);
  });

  it("treats an older backend without `models` as unknown, not missing", () => {
    const rows = readinessRows({ ...READY, models: undefined });
    expect(rows[2].state).toBe("checking");
    expect(rows[3].state).toBe("checking");
  });
});

describe("ingestProgressLine", () => {
  const base: IngestStatus = {
    state: "running",
    progress: 40,
    folder_label: "notes",
    documents: 5,
    documents_done: 2,
    chunks: 0,
    files: [],
    error: null,
  };

  it("counts files while running", () => {
    expect(ingestProgressLine(base)).toBe("Indexing notes: 2 of 5 files");
  });

  it("passes the job's error through", () => {
    expect(ingestProgressLine({ ...base, state: "error", error: "Ollama is down" })).toBe(
      "Indexing stopped: Ollama is down",
    );
  });
});

describe("examplePrompts", () => {
  it("offers neutral prompts and names the first indexed file", () => {
    const prompts = examplePrompts([
      { file_path: "notes/kubernetes.md", passages: 3, indexed_at: "", has_wiki_page: false },
    ]);
    expect(prompts).toHaveLength(2);
    expect(prompts[0]).toBe("What topics do my documents cover?");
    expect(prompts[1]).toBe("Summarise the key points of kubernetes.md");
  });

  it("falls back to a generic prompt before the file list loads", () => {
    expect(examplePrompts([])[1]).toBe("Summarise the key points of my notes");
  });
});
