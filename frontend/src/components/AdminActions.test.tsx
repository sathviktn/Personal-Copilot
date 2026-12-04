/**
 * Tests for the admin page's destructive actions (#185): each one asks for
 * a typed confirmation that names what is deleted and that it cannot be
 * undone, is disabled while a job is writing, and shows the API's 409.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AdminApi, AdminStats } from "../api/admin";
import { ApiError } from "../api/client";
import { AdminActions } from "./AdminActions";

const STATS: AdminStats = {
  conversations: 2,
  messages: 4,
  sources: 1,
  chunks: { raw: 3, wiki: 2 },
  files: { raw: 2, wiki: 2 },
  email_facts: 0,
  reminders: 0,
  traces: 1,
  jobs: { ingest: "idle", wiki: "idle", watcher: "idle" },
};

function setup(stats: AdminStats = STATS, admin: Partial<AdminApi> = {}) {
  const bound = {
    clearConversations: vi.fn(async () => ({ conversations: 2, messages: 4, traces: 1 })),
    clearIndex: vi.fn(async () => ({ chunks: 2, sources: 0 })),
    clearReminders: vi.fn(async () => ({ email_facts: 0, reminders: 0 })),
    reset: vi.fn(async () => ({ conversations: 2 })),
    ...admin,
  } as unknown as AdminApi;
  const onDone = vi.fn(async () => undefined);
  const describeError = vi.fn((error: unknown) =>
    error instanceof ApiError ? String((error.body as { detail: string }).detail) : "failed",
  );
  render(
    <AdminActions
      admin={bound}
      stats={stats}
      sources={[]}
      dark={false}
      onDone={onDone}
      describeError={describeError}
    />,
  );
  return { bound, onDone };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("AdminActions", () => {
  it("confirms by typed word, naming what goes and that it is permanent", async () => {
    const user = userEvent.setup();
    const { bound, onDone } = setup();

    await user.click(screen.getByRole("button", { name: "Clear conversations" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("2 conversations, 4 messages");
    expect(dialog).toHaveTextContent(/cannot be undone/i);
    const confirm = within(dialog).getByRole("button", { name: "Delete" });
    expect(confirm).toBeDisabled();

    await user.type(within(dialog).getByLabelText(/Type conversations to confirm/), "conversation");
    expect(confirm).toBeDisabled();
    await user.type(within(dialog).getByLabelText(/Type conversations to confirm/), "s");
    await user.click(confirm);

    expect(bound.clearConversations).toHaveBeenCalledOnce();
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Removed 2 conversations, 4 messages, 1 trace.",
    );
    expect(onDone).toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("clears the chosen index namespace", async () => {
    const user = userEvent.setup();
    const { bound } = setup();

    await user.click(screen.getByRole("button", { name: "Clear wiki pages" }));
    await user.type(screen.getByLabelText(/Type wiki to confirm/), "wiki");
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(bound.clearIndex).toHaveBeenCalledWith("wiki");
  });

  it("cancel deletes nothing", async () => {
    const user = userEvent.setup();
    const { bound } = setup();

    await user.click(screen.getByRole("button", { name: "Reset everything" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(bound.reset).not.toHaveBeenCalled();
  });

  it("disables every action while a job is writing", () => {
    setup({ ...STATS, jobs: { ...STATS.jobs, ingest: "running" } });

    expect(screen.getByText("Wait for the ingest to finish.")).toBeInTheDocument();
    for (const name of ["Clear conversations", "Clear the whole index", "Reset everything"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
  });

  it("shows the API's 409 when a job started in the meantime", async () => {
    const user = userEvent.setup();
    setup(STATS, {
      reset: vi.fn().mockRejectedValue(
        new ApiError("409 Cannot reset", 409, {
          detail: "Cannot reset while a job is running: source sync",
        }),
      ),
    });

    await user.click(screen.getByRole("button", { name: "Reset everything" }));
    await user.type(screen.getByLabelText(/Type reset to confirm/), "reset");
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Cannot reset while a job is running: source sync",
    );
  });
});
