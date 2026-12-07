/**
 * Tests for the owner's admin page (#185): unlock, then each read-only
 * section against a fake bound admin client.
 *
 * The admin client is replaced through a module mock, so these tests check
 * what the page does with each answer; `src/api/admin.test.ts` checks what
 * goes over the wire.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminApi, AdminStats, AdminTrace } from "../api/admin";
import { ApiError, api } from "../api/client";
import AdminPage from "./AdminPage";

const adminApiMock = vi.hoisted(() => vi.fn());
vi.mock("../api/admin", async (original) => ({
  ...(await original<typeof import("../api/admin")>()),
  adminApi: adminApiMock,
}));

const TYPED = "typed-value-for-tests-0185";

const STATS: AdminStats = {
  conversations: 1,
  messages: 2,
  sources: 1,
  chunks: { raw: 3, wiki: 1 },
  files: { raw: 2, wiki: 1 },
  email_facts: 0,
  reminders: 0,
  traces: 1,
  jobs: { ingest: "idle", wiki: "idle", watcher: "idle" },
};

const TRACE: AdminTrace = {
  id: "trace-1",
  created_at: "2026-12-03T09:01:00Z",
  question: "Where is alpha?",
  mode: "medium",
  top_k: 10,
  streamed: true,
  outcome: "answered",
  answer_tier: "raw",
  refused: false,
  wiki_refused: true,
  error: null,
  tiers: [
    { tier: "wiki", passages: 1, result: "refused" },
    {
      tier: "raw",
      passages: 2,
      result: "answered",
      rounds: [
        {
          round: 1,
          verdict: "insufficient",
          search_query_chars: 10,
          search_query_hash: "abcdef012345",
          search_timed_out: false,
          added_passages: 1,
          check_ms: 640,
        },
      ],
    },
  ],
  passages: [
    { tier: "raw", namespace: "raw", file_path: "notes/a.md", page_number: 1, chunk_index: 0, score: 0.8123, rank: 1, cited: true },
    { tier: "raw", namespace: "raw", file_path: "notes/b.md", page_number: 1, chunk_index: 2, score: 0.51, rank: 2, cited: false, round: 2 },
  ],
  timings: { hyde_ms: null, embed_ms: 10, retrieve_ms: 5, generate_ms: 1400, first_token_ms: 400, total_ms: 1520 },
  config: { hybrid_search: true },
  conversation_id: "chat-1",
  message_id: "msg-2",
};

/** A fake bound client with sensible answers for every read. */
function fakeAdmin(overrides: Partial<Record<keyof AdminApi, unknown>> = {}): AdminApi {
  return {
    stats: vi.fn(async () => STATS),
    config: vi.fn(async () => ({ llm_model: "qwen3:14b", embed_model: "nomic-embed-text", admin_api_token: "***" })),
    conversations: vi.fn(async () => ({
      total: 1,
      conversations: [
        { id: "chat-1", title: "Alpha chat", created_at: "2026-12-03T09:00:00Z", updated_at: "2026-12-03T09:01:00Z", message_count: 2, last_message_at: "2026-12-03T09:01:00Z" },
      ],
    })),
    conversation: vi.fn(async () => ({
      id: "chat-1",
      title: "Alpha chat",
      created_at: "2026-12-03T09:00:00Z",
      updated_at: "2026-12-03T09:01:00Z",
      messages: [
        { id: "msg-1", role: "user", content: "Where is alpha?", sources: [], created_at: "2026-12-03T09:00:00Z", trace_id: null },
        {
          id: "msg-2",
          role: "assistant",
          content: "In notes/a.md.",
          sources: [{ file_path: "notes/a.md", namespace: "raw", score: 0.81, passages: 2 }],
          created_at: "2026-12-03T09:01:00Z",
          trace_id: "trace-1",
        },
      ],
    })),
    files: vi.fn(async () => ({
      files: [
        { file_path: "notes/a.md", namespace: "raw", chunks: 2 },
        { file_path: "notes/b.md", namespace: "raw", chunks: 1 },
        { file_path: "wiki/notes/a.md", namespace: "wiki", chunks: 1 },
      ],
    })),
    chunks: vi.fn(async (path: string, namespace: string) => ({
      chunks: [
        { file_path: path, namespace, page_number: 1, chunk_index: 0, source_type: "local", indexed_at: "2026-12-01T00:00:00Z", content: `${namespace} text of ${path}` },
      ],
    })),
    traces: vi.fn(async () => ({
      traces: [{ ...TRACE, passages: 2, cited: 1 }],
    })),
    trace: vi.fn(async () => TRACE),
    clearConversations: vi.fn(),
    clearIndex: vi.fn(),
    clearReminders: vi.fn(),
    reset: vi.fn(),
    ...overrides,
  } as unknown as AdminApi;
}

/** Type the token and press Unlock. */
async function unlock(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("Admin token"), TYPED);
  await user.click(screen.getByRole("button", { name: "Unlock" }));
}

beforeEach(() => {
  adminApiMock.mockReset();
  vi.spyOn(api, "listSources").mockResolvedValue({
    sources: [
      {
        id: "s-1",
        type: "local",
        label: "Notes",
        detail: "/notes",
        status: "error",
        progress: 0,
        documents: 2,
        chunks: 3,
        error: "Folder not found",
        last_synced_at: "2026-12-02T00:00:00Z",
        created_at: "2026-12-01T00:00:00Z",
      },
    ],
  });
  vi.spyOn(api, "wikiStatus").mockResolvedValue({
    state: "idle",
    pages: 1,
    chunks: 1,
    last_compiled_at: null,
    error: null,
    stale: true,
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("AdminPage", () => {
  it("explains a 404 probe and stays locked", async () => {
    const user = userEvent.setup();
    adminApiMock.mockReturnValue(
      fakeAdmin({ stats: vi.fn().mockRejectedValue(new ApiError("404 Not Found", 404, null)) }),
    );
    render(<AdminPage />);

    await unlock(user);

    expect(await screen.findByRole("alert")).toHaveTextContent(/not available/i);
    expect(screen.getByLabelText("Admin token")).toBeInTheDocument();
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  it("unlocks into the overview, and Lock forgets the token", async () => {
    const user = userEvent.setup();
    adminApiMock.mockReturnValue(fakeAdmin());
    render(<AdminPage />);

    await unlock(user);

    const overview = await screen.findByRole("region", { name: "Overview" });
    expect(within(overview).getByText("qwen3:14b")).toBeInTheDocument();
    expect(within(overview).getByText("stale")).toBeInTheDocument();
    expect(within(overview).getByText("Chats").nextSibling).toHaveTextContent("1");

    await user.click(screen.getByRole("button", { name: "Lock" }));
    expect(screen.getByLabelText("Admin token")).toHaveValue("");
  });

  it("reads a conversation and opens the trace behind an answer", async () => {
    const user = userEvent.setup();
    adminApiMock.mockReturnValue(fakeAdmin());
    render(<AdminPage />);
    await unlock(user);

    await user.click(await screen.findByRole("button", { name: "Conversations" }));
    await user.click(await screen.findByRole("button", { name: /Alpha chat/ }));
    expect(await screen.findByText("In notes/a.md.")).toBeInTheDocument();
    expect(screen.getByText(/notes\/a\.md · score 0\.81/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open trace" }));
    const trace = await screen.findByRole("region", { name: "Trace" });
    expect(within(trace).getByText("wiki: 1 passage, refused")).toBeInTheDocument();
    expect(within(trace).getByText("raw: 2 passages, answered")).toBeInTheDocument();
    expect(
      within(trace).getByText(
        "Check 1: insufficient; searched again (10-character query #abcdef012345), +1 passage · 640 ms",
      ),
    ).toBeInTheDocument();
    expect(within(trace).getByRole("columnheader", { name: "Round" })).toBeInTheDocument();
    expect(within(trace).getByText("0.81")).toBeInTheDocument();
    expect(within(trace).getByText("1.5 s")).toBeInTheDocument();
    expect(within(trace).getAllByLabelText("cited")).toHaveLength(1);
  });

  it("shows documents and wiki pages side by side", async () => {
    const user = userEvent.setup();
    adminApiMock.mockReturnValue(fakeAdmin());
    render(<AdminPage />);
    await unlock(user);

    await user.click(await screen.findByRole("button", { name: "Knowledge base" }));
    await user.click(await screen.findByRole("button", { name: /notes\/a\.md/ }));

    expect(await screen.findByText("raw text of notes/a.md")).toBeInTheDocument();
    expect(await screen.findByText("wiki text of wiki/notes/a.md")).toBeInTheDocument();
  });

  it("lists sources with their errors", async () => {
    const user = userEvent.setup();
    adminApiMock.mockReturnValue(fakeAdmin());
    render(<AdminPage />);
    await unlock(user);

    await user.click(await screen.findByRole("button", { name: "Sources" }));

    const sources = screen.getByRole("region", { name: "Sources" });
    expect(within(sources).getByText("Notes")).toBeInTheDocument();
    expect(within(sources).getByText("Folder not found")).toBeInTheDocument();
  });

  it("locks again when a section gets a 401", async () => {
    const user = userEvent.setup();
    adminApiMock.mockReturnValue(
      fakeAdmin({ traces: vi.fn().mockRejectedValue(new ApiError("401 Invalid admin token", 401, null)) }),
    );
    render(<AdminPage />);
    await unlock(user);

    await user.click(await screen.findByRole("button", { name: "Traces" }));

    await waitFor(() => expect(screen.getByLabelText("Admin token")).toBeInTheDocument());
    expect(screen.getByRole("alert")).toHaveTextContent(/token is not right/i);
  });
});
