/**
 * Idle network traffic in a real browser (#256).
 *
 * Before #256 an idle page made about one request a second: `/sources`
 * every 2 s, wiki and watcher status every 3 s, `/gmail/status` every 30 s
 * (a 404 and a console error with Gmail off) and `/reminders` every 60 s.
 *
 * This spec loads the app with the default config (Gmail off, nothing
 * running) under Playwright's fake clock and proves:
 *
 * - no request to `/gmail/*` or `/reminders`, ever;
 * - `/sources` is fetched once on load, and again only at the slow idle
 *   interval (30 s), not every 2 s;
 * - no console error.
 */
import { expect, test } from "@playwright/test";

import { installFakeBackend } from "./fakeBackend";

/** The slow interval idle pollers use (src/polling.ts). */
const IDLE_POLL_MS = 30_000;

test("an idle page with Gmail off stays quiet (#256)", async ({ page }) => {
  await page.clock.install();
  await installFakeBackend(page, { answer: "unused", sources: [] });
  const paths: string[] = [];
  page.on("request", (request) => paths.push(new URL(request.url()).pathname));
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Knowledge base" })).toBeVisible();
  const count = (path: string) => paths.filter((p) => p === path).length;
  await expect.poll(() => count("/sources")).toBe(1);

  // Just short of the idle interval: still the one load-time fetch.
  await page.clock.runFor(IDLE_POLL_MS - 1_000);
  expect(count("/sources")).toBe(1);
  expect(count("/wiki/status")).toBe(1);
  expect(count("/watcher/status")).toBe(1);

  // Past it: one more, not fifteen.
  await page.clock.runFor(2_000);
  await expect.poll(() => count("/sources")).toBe(2);

  expect(paths.filter((p) => p.startsWith("/gmail") || p.startsWith("/reminders"))).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
