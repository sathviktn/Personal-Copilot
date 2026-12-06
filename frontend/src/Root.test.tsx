/**
 * Tests for the root switch between the app and the admin page (#185).
 *
 * The load-bearing one: the normal app, at its normal address, makes no
 * request to the admin API and shows no admin UI or link. The admin page
 * exists only at `#admin`, is loaded only there, and itself sends nothing
 * until the owner submits a token.
 */
import "@testing-library/jest-dom/vitest";

import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ADMIN_HASH, Root } from "./Root";

/** Canned bodies for the routes the normal app reads on load. */
const BODIES: Record<string, unknown> = {
  "/health": { status: "ok", version: "0", ollama: true, db: true },
  "/conversations": { conversations: [] },
  "/sources": { sources: [] },
  "/knowledge/summary": { files: 0, passages: 0, wiki: { state: "not_compiled", pages: 0, compiled_at: null } },
  "/knowledge/files": { files: [] },
  "/reminders": { reminders: [] },
};

/** Every URL `fetch` was called with during the test. */
let requested: string[] = [];

function installFetch() {
  requested = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requested.push(url);
      const path = url.split("?")[0];
      const body = BODIES[path];
      // Anything else (Gmail, Drive, …) answers as a disabled feature does.
      return body === undefined
        ? new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 })
        : new Response(JSON.stringify(body), { status: 200 });
    }),
  );
}

function installBrowserStubs() {
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      clear: () => store.clear(),
      getItem: (key: string) => store.get(key) ?? null,
      removeItem: (key: string) => store.delete(key),
      setItem: (key: string, value: string) => store.set(key, value),
    },
  });
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: true,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }),
  });
}

/** Let effects, polls' first ticks and lazy imports settle. */
async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
}

beforeEach(() => {
  installBrowserStubs();
  installFetch();
  window.location.hash = "";
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

describe("Root", () => {
  it("renders the normal app with no admin request, UI or link", async () => {
    render(<Root />);
    await settle();

    expect(requested.length).toBeGreaterThan(0);
    expect(requested.filter((url) => url.includes("admin"))).toEqual([]);
    expect(screen.queryByText(/admin/i)).toBeNull();
    expect(document.querySelector(`a[href*="${ADMIN_HASH}"]`)).toBeNull();
    expect(screen.queryByTestId("admin-page")).toBeNull();
  });

  it("shows the admin page only at #admin, and it sends nothing until unlocked", async () => {
    window.location.hash = ADMIN_HASH;
    render(<Root />);

    expect(await screen.findByTestId("admin-page")).toBeInTheDocument();
    await settle();
    expect(requested).toEqual([]);
    expect(screen.getByLabelText("Admin token")).toHaveAttribute("type", "password");
  });

  it("switches when the hash changes", async () => {
    render(<Root />);
    await settle();

    await act(async () => {
      window.location.hash = ADMIN_HASH;
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(await screen.findByTestId("admin-page")).toBeInTheDocument();

    await act(async () => {
      window.location.hash = "";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(screen.queryByTestId("admin-page")).toBeNull();
  });
});
