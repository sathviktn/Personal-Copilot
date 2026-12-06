/**
 * First-run guide (#207) in a real browser: empty app → first cited answer,
 * at tablet and phone widths, in both themes.
 *
 * Against the fake backend, which starts with nothing indexed and no chats:
 *
 * - the guide shows in the chat area with every readiness check "Ready",
 *   and says that nothing leaves the machine;
 * - "Choose files" opens the shared upload picker; once indexing finishes,
 *   step 3 offers example prompts, one of which fills the composer;
 * - sending it gives a cited answer and the guide is gone;
 * - after a reload (the index is no longer empty) it does not come back;
 * - the page never scrolls sideways and the card uses the theme's palette.
 *
 * A second case seeds an index: an existing user never sees the guide.
 */
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { installFakeBackend } from "./fakeBackend";

const DOC_NAME = "garden-notes.md";
const PROMPT = "What topics do my documents cover?";
const ANSWER = "Your notes cover tomato planting and watering.";

/** Horizontal overflow of the whole page, in pixels (0 = no side scroll). */
async function pageOverflow(page: Page): Promise<number> {
  return page.locator("html").evaluate((el) => el.scrollWidth - el.clientWidth);
}

for (const viewport of [
  { width: 800, height: 900 },
  { width: 375, height: 812 },
]) {
  for (const theme of ["light", "dark"] as const) {
    test(`first-run guide leads to a cited answer at ${viewport.width} px (${theme})`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.addInitScript((chosen) => {
        localStorage.setItem("copilot_settings", JSON.stringify({ version: 2, theme: chosen }));
      }, theme);
      const log = await installFakeBackend(page, {
        answer: ANSWER,
        sources: [{ file_path: DOC_NAME, score: 0.9, namespace: "raw" }],
      });
      await page.goto("/");

      // 1. Readiness, from /health.
      const guide = page.getByRole("region", { name: "Get started" });
      await expect(guide).toBeVisible();
      // Colours come from theme tokens (one class, two palettes): check the
      // class and that it resolves to this theme's surface colour.
      await expect(guide).toHaveClass(/\bbg-surface\b/);
      await expect(guide).toHaveCSS(
        "background-color",
        theme === "dark" ? "rgb(13, 19, 20)" : "rgb(244, 246, 246)",
      );
      await expect(guide.getByText(/Nothing leaves this machine/)).toBeVisible();
      await expect(guide.getByText("Ready", { exact: true })).toBeVisible();
      expect(await pageOverflow(page)).toBe(0);

      // 2. Add documents through the shared picker.
      const chooserPromise = page.waitForEvent("filechooser");
      await guide.getByRole("button", { name: "Choose files" }).click();
      const chooser = await chooserPromise;
      await chooser.setFiles({
        name: DOC_NAME,
        mimeType: "text/markdown",
        buffer: Buffer.from("# Garden\n\nPlant tomatoes in October.\n"),
      });
      await expect.poll(() => log.uploadedFiles).toEqual([DOC_NAME]);
      // The upload opens the Artifacts pane, which overlays the chat below xl.
      await expect(page.getByText(/^1 added/)).toBeVisible();
      await page.getByRole("button", { name: "Hide artifacts" }).click();
      await expect(guide.getByText("1 document indexed")).toBeVisible();

      // 3. An example prompt fills the composer; sending it is the user's call.
      await guide.getByRole("button", { name: PROMPT }).click();
      const composer = page.getByPlaceholder(/Ask a question/);
      await expect(composer).toHaveValue(PROMPT);
      expect(await pageOverflow(page)).toBe(0);
      await composer.press("Enter");

      await expect(page.getByText(ANSWER)).toBeVisible();
      await expect(page.getByText("90% match")).toBeVisible();
      await expect(guide).toHaveCount(0);

      // Gone for good: the finished run is remembered across a reload.
      await page.reload();
      await expect(page.getByText("Ask anything about your documents")).toBeVisible();
      await expect(page.getByRole("region", { name: "Get started" })).toHaveCount(0);
      expect(log.unexpected).toEqual([]);
    });
  }
}

test("an existing user with indexed files never sees the guide", async ({ page }) => {
  const log = await installFakeBackend(
    page,
    { answer: "unused", sources: [] },
    { indexedFiles: [{ file_path: "notes/plan.md", passages: 4 }] },
  );
  await page.goto("/");
  await expect(page.getByText("Ask anything about your documents")).toBeVisible();
  await expect(page.getByRole("region", { name: "Get started" })).toHaveCount(0);
  expect(log.unexpected).toEqual([]);
});
