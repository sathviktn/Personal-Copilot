/**
 * Sidebar checks in a real browser (#186): collapsible rail and row menus.
 *
 * What jsdom cannot prove and this spec does:
 *
 * - At desktop width the sidebar really shrinks to the slim rail, the choice
 *   survives a reload, and nothing scrolls sideways.
 * - The "More options" menu of the *last* row in a long, scrolled chat list
 *   opens fully on screen and is the topmost element where it is drawn, so
 *   the list's `overflow-y-auto` does not clip it (it is a fixed portal).
 * - Below `lg` the drawer ignores a stored "collapsed" choice, offers no
 *   collapse toggle, and shows the menu button without hover (touch).
 * - Deleting the active chat shows the saved messages of the chat that
 *   takes over, and unopened rows show the server's count (#188).
 */
import { expect, test } from "@playwright/test";

import { installFakeBackend } from "./fakeBackend";

const ANSWER = { answer: "unused", sources: [] };

/** 30 persisted chats: enough to make the list scroll at 720 px tall. */
const MANY = Array.from({ length: 30 }, (_, i) => ({
  id: `conv-${i + 1}`,
  title: `Chat ${String(i + 1).padStart(2, "0")}`,
}));

test("collapses to a rail at desktop width and remembers it", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const log = await installFakeBackend(page, ANSWER);
  await page.goto("/");

  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  const expand = page.getByRole("button", { name: "Expand sidebar" });
  await expect(expand).toBeVisible();
  await expect(page.getByRole("heading", { name: "Knowledge base" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Sources" })).toBeVisible();
  // The rail is slim: wait out the width transition, then measure.
  await expect
    .poll(async () => (await page.locator("#app-sidebar aside").boundingBox())?.width)
    .toBeLessThanOrEqual(64);

  await page.reload();
  await expect(page.getByRole("button", { name: "Expand sidebar" })).toBeVisible();

  await page.getByRole("button", { name: "Expand sidebar" }).click();
  await expect(page.getByRole("heading", { name: "Knowledge base" })).toBeVisible();
  const overflow = await page
    .locator("html")
    .evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(overflow).toBe(0);
  expect(log.unexpected).toEqual([]);
});

test("the last row's menu opens on screen and deletes the chat", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  const log = await installFakeBackend(page, ANSWER, { conversations: MANY });
  await page.goto("/");

  const lastTitle = MANY[MANY.length - 1]!.title;
  const row = page.getByRole("button", { name: new RegExp(`^${lastTitle}`) });
  await row.scrollIntoViewIfNeeded();
  await row.hover();
  const trigger = page.getByRole("button", { name: `More options for ${lastTitle}`, exact: true });
  await trigger.click();

  const menu = page.getByRole("menu", { name: `More options for ${lastTitle}` });
  await expect(menu).toBeVisible();
  const item = menu.getByRole("menuitem", { name: "Delete" });
  await expect(item).toBeFocused();

  // Fully inside the viewport, and not covered or clipped where it is drawn.
  const box = await menu.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.y).toBeGreaterThanOrEqual(0);
  expect(box!.y + box!.height).toBeLessThanOrEqual(720);
  const topmost = await item.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return el.ownerDocument.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el;
  });
  expect(topmost).toBe(true);

  // Escape closes and puts focus back on the button.
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();

  await trigger.click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await expect(page.getByRole("button", { name: `More options for ${lastTitle}` })).toHaveCount(0);
  expect(log.deleted).toEqual([MANY[MANY.length - 1]!.id]);
  expect(log.unexpected).toEqual([]);
});

test("the small-screen drawer is always full and shows row menus without hover", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  // A collapsed choice saved on a wide screen must not shrink the drawer.
  await page.addInitScript(() => {
    globalThis.localStorage.setItem("copilot_sidebar_collapsed", "true");
  });
  await installFakeBackend(page, ANSWER, { conversations: MANY.slice(0, 3) });
  await page.goto("/");

  await page.getByRole("button", { name: "Open menu" }).click();
  await expect(page.getByRole("heading", { name: "Knowledge base" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Collapse sidebar|Expand sidebar/ })).toHaveCount(0);

  const trigger = page.getByRole("button", { name: "More options for Chat 02", exact: true });
  await expect(trigger).toHaveCSS("opacity", "1");
  await trigger.click();
  await expect(page.getByRole("menuitem", { name: "Delete" })).toBeVisible();

  // Escape closes the menu but leaves the drawer open.
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open menu" })).toHaveAttribute("aria-expanded", "true");

  const overflow = await page
    .locator("html")
    .evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(overflow).toBe(0);
});

test("deleting the active chat shows the next chat's saved messages (#188)", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const log = await installFakeBackend(page, ANSWER, {
    conversations: [
      { id: "conv-a", title: "Chat A", messages: [{ role: "user", content: "Question in A" }] },
      {
        id: "conv-b",
        title: "Chat B",
        messages: [
          { role: "user", content: "Question in B" },
          { role: "assistant", content: "Answer in B" },
          { role: "user", content: "Follow-up in B" },
          { role: "assistant", content: "Second answer in B" },
        ],
      },
    ],
  });
  await page.goto("/");

  // Chat A is active and loaded; Chat B is unopened but shows its real count.
  await expect(page.getByText("Question in A")).toBeVisible();
  const rowB = page.getByRole("button", { name: /^Chat B/ });
  await expect(rowB).toContainText("4 messages");

  await page.getByRole("button", { name: "More options for Chat A", exact: true }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();

  // Chat B takes over with its history on screen, not the empty state.
  await expect(page.getByRole("heading", { name: "Chat B" })).toBeVisible();
  await expect(page.getByText("Second answer in B")).toBeVisible();
  await expect(page.getByText("Ask anything about your documents")).toHaveCount(0);
  await expect(rowB).toContainText("4 messages");
  expect(log.deleted).toEqual(["conv-a"]);
  expect(log.unexpected).toEqual([]);
});
