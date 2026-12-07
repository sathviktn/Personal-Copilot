/**
 * Tests for the admin page's pure display helpers (#185).
 */
import { describe, expect, it } from "vitest";

import { ApiError } from "./api/client";
import type { AdminStats, AdminTrace, TraceTier } from "./api/admin";
import {
  ACTIONS,
  actionBlockedReason,
  formatMs,
  formatScore,
  pairIndexedFiles,
  probeErrorMessage,
  removedSummary,
  runningJobs,
  roundLines,
  tierWalk,
  wikiStateLabel,
} from "./adminDisplay";

const STATS: AdminStats = {
  conversations: 2,
  messages: 4,
  sources: 1,
  chunks: { raw: 3, wiki: 2 },
  files: { raw: 2, wiki: 2 },
  email_facts: 1,
  reminders: 1,
  traces: 2,
  jobs: { ingest: "idle", wiki: "idle", watcher: "idle" },
};

describe("probeErrorMessage", () => {
  it("words 404 as not available, with how to switch it on", () => {
    const text = probeErrorMessage(new ApiError("404 Not Found", 404, null));
    expect(text).toMatch(/not available/i);
    expect(text).toContain("ADMIN_API_ENABLED=true");
    expect(text).toMatch(/24/);
  });

  it("words 401 as a wrong token", () => {
    expect(probeErrorMessage(new ApiError("401 Invalid admin token", 401, null))).toMatch(
      /token is not right/i,
    );
  });

  it("words anything else as unreachable, without echoing the error", () => {
    expect(probeErrorMessage(new ApiError("500 boom", 500, null))).toMatch(/HTTP 500/);
    expect(probeErrorMessage(new TypeError("Failed to fetch"))).toMatch(/could not reach/i);
  });
});

describe("runningJobs", () => {
  it("lists ingest, wiki compile and source sync when they run", () => {
    expect(runningJobs(STATS, [])).toEqual([]);
    expect(
      runningJobs({ ...STATS, jobs: { ingest: "running", wiki: "running", watcher: "running" } }, [
        { status: "syncing" },
        { status: "done" },
      ]),
    ).toEqual(["ingest", "wiki compile", "source sync"]);
  });

  it("blocks actions with a reason while something runs", () => {
    expect(actionBlockedReason([])).toBeNull();
    expect(actionBlockedReason(["ingest", "source sync"])).toBe(
      "Wait for the ingest and source sync to finish.",
    );
  });
});

describe("pairIndexedFiles", () => {
  it("puts each document next to its wiki page, wiki-only pages last", () => {
    const rows = pairIndexedFiles([
      { file_path: "notes/b.md", namespace: "raw", chunks: 1 },
      { file_path: "wiki/index.md", namespace: "wiki", chunks: 1 },
      { file_path: "notes/a.md", namespace: "raw", chunks: 2 },
      { file_path: "wiki/notes/a.md", namespace: "wiki", chunks: 1 },
    ]);

    expect(rows.map((r) => [r.raw?.file_path ?? null, r.wiki?.file_path ?? null])).toEqual([
      ["notes/a.md", "wiki/notes/a.md"],
      ["notes/b.md", null],
      [null, "wiki/index.md"],
    ]);
  });
});

describe("formatting", () => {
  it("formats milliseconds and scores", () => {
    expect(formatMs(null)).toBe("—");
    expect(formatMs(114.6)).toBe("115 ms");
    expect(formatMs(2345)).toBe("2.3 s");
    expect(formatScore(null)).toBe("—");
    expect(formatScore(0.8123)).toBe("0.81");
  });

  it("labels the wiki state", () => {
    // Pages come from /admin/stats (the index), freshness from /wiki/status.
    expect(wikiStateLabel(0, true)).toBe("not compiled");
    expect(wikiStateLabel(3, true)).toBe("stale");
    expect(wikiStateLabel(3, false)).toBe("up to date");
    expect(wikiStateLabel(3, null)).toBe("compiled (freshness unknown)");
    expect(wikiStateLabel(3, undefined)).toBe("compiled (freshness unknown)");
  });

  it("summarises removed rows", () => {
    expect(removedSummary({ conversations: 2, messages: 1, traces: 0 })).toBe(
      "Removed 2 conversations, 1 message, 0 traces.",
    );
    expect(removedSummary({ chunks: 1, sources: 0, email_facts: 3 })).toBe(
      "Removed 1 passage, 0 sources, 3 bill facts.",
    );
  });
});

describe("roundLines (#171, #254)", () => {
  const base = {
    round: 1,
    search_query_chars: null,
    search_query_hash: null,
    search_timed_out: false,
    added_passages: 0,
    check_ms: 640,
  };

  it("says why a tier was searched again and what it found", () => {
    const tier: TraceTier = {
      tier: "raw",
      passages: 3,
      result: "answered",
      rounds: [
        { ...base, verdict: "insufficient", search_query_chars: 20, search_query_hash: "a1b2c3d4e5f6", added_passages: 1, check_ms: 812.4 },
        { ...base, round: 2, verdict: "sufficient", check_ms: 1520 },
      ],
    };

    expect(roundLines(tier)).toEqual([
      "Check 1: insufficient; searched again (20-character query #a1b2c3d4e5f6), +1 passage · 812 ms",
      "Check 2: sufficient · 1.5 s",
    ]);
  });

  it("names a check that stopped the loop without a search", () => {
    const tier: TraceTier = {
      tier: "raw",
      passages: 1,
      result: "answered",
      rounds: [
        { ...base, verdict: "timeout" },
        { ...base, round: 2, verdict: "failed" },
        { ...base, round: 3, verdict: "insufficient" },
      ],
    };

    expect(roundLines(tier)).toEqual([
      "Check 1: time cap reached · 640 ms",
      "Check 2: check failed · 640 ms",
      "Check 3: insufficient; no new query to search · 640 ms",
    ]);
  });

  it("says when the search again ran out of time (#254)", () => {
    const tier: TraceTier = {
      tier: "raw",
      passages: 1,
      result: "answered",
      rounds: [
        { ...base, verdict: "insufficient", search_query_chars: 9, search_query_hash: "0123456789ab", search_timed_out: true },
      ],
    };

    expect(roundLines(tier)).toEqual([
      "Check 1: insufficient; search again (9-character query #0123456789ab) stopped at the time cap · 640 ms",
    ]);
  });

  it("never shows query text, even from a row stored before #254", () => {
    const old = { ...base, verdict: "insufficient", search_query: "secret words", missing: "Dana has it" };
    const lines = roundLines({ tier: "raw", passages: 1, result: "answered", rounds: [old as never] });
    expect(lines.join(" ")).not.toMatch(/secret words|Dana/);
  });

  it("is empty for a trace stored before #171 (no rounds field)", () => {
    expect(roundLines({ tier: "raw", passages: 1, result: "answered" })).toEqual([]);
  });
});

describe("tierWalk", () => {
  it("describes each tier tried, in order", () => {
    const trace = {
      tiers: [
        { tier: "wiki", passages: 3, result: "refused" },
        { tier: "raw", passages: 1, result: "answered" },
      ],
    } as Pick<AdminTrace, "tiers">;

    expect(tierWalk(trace)).toEqual([
      "wiki: 3 passages, refused",
      "raw: 1 passage, answered",
    ]);
  });

  it("says when no tier was tried", () => {
    expect(tierWalk({ tiers: [] })).toEqual(["No retrieval (greeting or error before retrieval)"]);
  });
});

describe("ACTIONS", () => {
  it("names what each action deletes, that it cannot be undone, and a confirm word", () => {
    for (const action of ACTIONS) {
      const text = action.describe(STATS);
      expect(text).toMatch(/cannot be undone/i);
      expect(action.confirmWord).toMatch(/^[a-z]+$/);
    }
    const reset = ACTIONS.find((a) => a.id === "reset");
    expect(reset?.describe(STATS)).toContain("2 conversations");
    expect(reset?.describe(STATS)).toContain("5 passages");
  });
});
