/**
 * Tests for the Settings-page Gmail card (#82).
 *
 * The card is a small container (it owns `useGmail`), so these tests spy
 * on the `api` object exactly like `Phase2Controls.test.tsx` does. They
 * pin the acceptance criteria: the destructive action sits behind a
 * confirm dialog (cancel = no request, confirm = `DELETE /gmail` + toast),
 * **Reconnect Gmail** appears only for `reason="reauth_required"`, and
 * "Sync now" triggers `POST /gmail/sync`.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "../api/client";
import type { GmailDisconnectResponse, GmailStatus } from "../api/client";
import { useGmail } from "../hooks/useGmail";
import type { GmailToast } from "../hooks/useGmail";
import { GmailCard } from "./GmailCard";

/** A connected, idle account that has synced before. */
function gmailStatus(overrides: Partial<GmailStatus> = {}): GmailStatus {
  return {
    connected: true,
    reason: null,
    token_path: ".local/gmail-token.json",
    sync: {
      status: "idle",
      history_id_present: true,
      last_full_sync_at: "2026-12-03T09:00:00Z",
      last_partial_sync_at: "2026-12-03T09:15:00Z",
      last_error: null,
      is_syncing: false,
    },
    ...overrides,
  };
}

const reauthStatus = gmailStatus({
  connected: false,
  reason: "reauth_required",
  sync: { ...gmailStatus().sync, status: "error", last_error: "reauth_required" },
});

const disconnected: GmailDisconnectResponse = {
  revoked: true,
  revoke_error: null,
  facts_deleted: 3,
  reminders_deleted: 2,
  token_deleted: true,
};

/** The card with a real hook behind it, as the shell wires it. */
function Harness({ onToast }: { onToast: GmailToast }) {
  return <GmailCard gmail={useGmail(onToast)} />;
}

function renderCard() {
  const onToast = vi.fn();
  render(<Harness onToast={onToast} />);
  return { onToast };
}

describe("GmailCard", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows connection state, last sync time, and a Sync now action", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(gmailStatus());
    const syncNow = vi
      .spyOn(api, "gmailSyncNow")
      .mockResolvedValue({ status: "started" });
    const { onToast } = renderCard();

    expect(await screen.findByText("Connected")).toBeVisible();
    expect(screen.getByText(/Last sync/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Sync now" }));

    expect(syncNow).toHaveBeenCalledTimes(1);
    expect(onToast).toHaveBeenCalledWith("Gmail sync started", "info");
  });

  it("disables Sync now while a sync is running", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(
      gmailStatus({ sync: { ...gmailStatus().sync, is_syncing: true } }),
    );
    renderCard();

    expect(await screen.findByRole("button", { name: "Syncing…" })).toBeDisabled();
  });

  it("reports an already-running sync (409) as info, not an error", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(gmailStatus());
    vi.spyOn(api, "gmailSyncNow").mockRejectedValue(
      new ApiError("409 Gmail sync already running", 409, null),
    );
    const { onToast } = renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Sync now" }));

    expect(onToast).toHaveBeenCalledWith("A Gmail sync is already running", "info");
  });

  it("cancelling the confirm dialog deletes nothing", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(gmailStatus());
    const remove = vi.spyOn(api, "gmailDisconnect").mockResolvedValue(disconnected);
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Disconnect & delete Gmail data" }),
    );
    const dialog = screen.getByRole("dialog");
    // The dialog states exactly what will be deleted before anything is.
    expect(dialog).toHaveTextContent(/revokes this app's access/i);
    expect(dialog).toHaveTextContent(/token file/i);
    expect(dialog).toHaveTextContent(/bills and reminders/i);
    expect(dialog).toHaveTextContent(/sync history/i);
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(remove).not.toHaveBeenCalled();
  });

  it("confirming calls DELETE /gmail and shows a success toast", async () => {
    vi.spyOn(api, "gmailStatus")
      .mockResolvedValueOnce(gmailStatus())
      .mockResolvedValue(
        gmailStatus({ connected: false, reason: "not_connected" }),
      );
    const remove = vi.spyOn(api, "gmailDisconnect").mockResolvedValue(disconnected);
    const { onToast } = renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Disconnect & delete Gmail data" }),
    );
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Disconnect & delete",
      }),
    );

    expect(remove).toHaveBeenCalledTimes(1);
    expect(onToast).toHaveBeenCalledWith(
      "Gmail disconnected. Deleted 3 bills and 2 reminders.",
      "success",
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Connect Gmail" })).toBeVisible();
  });

  it("warns when Google could not be reached but local data was deleted", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(gmailStatus());
    vi.spyOn(api, "gmailDisconnect").mockResolvedValue({
      ...disconnected,
      revoked: false,
      revoke_error: "ConnectError: could not reach Google to revoke",
    });
    const { onToast } = renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Disconnect & delete Gmail data" }),
    );
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Disconnect & delete",
      }),
    );

    await waitFor(() => expect(onToast).toHaveBeenCalledTimes(1));
    const [message, tone] = onToast.mock.calls[0];
    expect(tone).toBe("error");
    expect(message).toMatch(/local Gmail data was deleted/i);
    expect(message).toMatch(/myaccount\.google\.com\/permissions/);
  });

  it.each([
    ["connected", gmailStatus()],
    ["not connected", gmailStatus({ connected: false, reason: "not_connected" })],
  ])("shows no Reconnect action when %s", async (_label, status) => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(status);
    renderCard();

    await screen.findByText(/Gmail/, { selector: "h3" });
    await waitFor(() => expect(api.gmailStatus).toHaveBeenCalled());
    expect(
      screen.queryByRole("button", { name: "Reconnect Gmail" }),
    ).not.toBeInTheDocument();
  });

  it("shows a prominent Reconnect action for reauth_required that restarts OAuth", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(reauthStatus);
    const authUrl = vi.spyOn(api, "gmailAuthUrl").mockResolvedValue({
      authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1",
    });
    const popup = { location: { href: "" }, opener: {}, close: vi.fn() };
    const open = vi
      .spyOn(window, "open")
      .mockReturnValue(popup as unknown as Window);
    renderCard();

    const reconnect = await screen.findByRole("button", { name: "Reconnect Gmail" });
    expect(screen.getByRole("alert")).toHaveTextContent(
      /existing reminders stay visible/i,
    );
    await userEvent.click(reconnect);

    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    await waitFor(() =>
      expect(popup.location.href).toBe(
        "https://accounts.google.com/o/oauth2/v2/auth?x=1",
      ),
    );
    expect(popup.opener).toBeNull(); // the OAuth tab cannot script this one
    expect(authUrl).toHaveBeenCalledTimes(1);
  });

  it("offers Connect Gmail before the first connection", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(
      gmailStatus({
        connected: false,
        reason: "not_connected",
        sync: { ...gmailStatus().sync, history_id_present: false },
      }),
    );
    renderCard();

    expect(await screen.findByRole("button", { name: "Connect Gmail" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Disconnect & delete Gmail data" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sync now" })).not.toBeInTheDocument();
  });

  it("shows Not connected with no failure line on a never-connected install (#141)", async () => {
    // A database written before #141 can still hold the error row the poll
    // loop used to record with no account; it must not read as a failure.
    vi.spyOn(api, "gmailStatus").mockResolvedValue(
      gmailStatus({
        connected: false,
        reason: "not_connected",
        sync: {
          status: "error",
          history_id_present: false,
          last_full_sync_at: null,
          last_partial_sync_at: null,
          last_error: "GmailAuthError during Gmail sync",
          is_syncing: false,
        },
      }),
    );
    renderCard();

    expect(await screen.findByText("Not connected")).toBeVisible();
    expect(screen.getByText("Never")).toBeVisible();
    expect(screen.queryByText(/Last sync failed/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect Gmail" })).toBeVisible();
  });

  it("still shows a real sync failure for a connected account", async () => {
    vi.spyOn(api, "gmailStatus").mockResolvedValue(
      gmailStatus({
        sync: { ...gmailStatus().sync, status: "error", last_error: "HTTPStatusError: HTTP 500" },
      }),
    );
    renderCard();

    expect(await screen.findByText("Last sync failed: HTTPStatusError: HTTP 500")).toBeVisible();
  });

  it("explains how to enable Gmail when the backend has it off (404)", async () => {
    vi.spyOn(api, "gmailStatus").mockRejectedValue(
      new ApiError("404 Gmail integration is disabled", 404, null),
    );
    renderCard();

    expect(await screen.findByText(/GMAIL_ENABLED=true/)).toBeVisible();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
