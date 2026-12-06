/**
 * Indexed files view (#183) in a real browser, at tablet and phone widths,
 * in both themes.
 *
 * Against the fake backend: one document is already indexed (a deep path
 * with 25 passages and a wiki page) and the spec uploads a second through
 * the composer. Then, from the Knowledge base panel in the sidebar drawer:
 *
 * - the view lists both files, proving it refreshed after the upload;
 * - opening the long file shows its passages in order, and "Load more"
 *   pages through to the end;
 * - the long path is shown in full and the page never scrolls sideways
 *   (the #159 narrow-width rules);
 * - the panel uses the theme's palette.
 */
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { installFakeBackend } from "./fakeBackend";

const UPLOADED = "kubernetes-notes.md";
const DEEP_PATH = "work/2026/projects/personal-copilot/design-reviews/indexed-files-walkthrough.md";

/** Upload one markdown file through the composer's ingest menu. */
async function uploadDoc(page: Page) {
  await page.getByRole("button", { name: "Ingest into this chat" }).click();
  const chooserPromise = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Upload files" }).click();
  const chooser = await chooserPromise;
  await chooser.setFiles({
    name: UPLOADED,
    mimeType: "text/markdown",
    buffer: Buffer.from("# Kubernetes\n\nA pod is the smallest deployable unit.\n"),
  });
}

/** Horizontal overflow of the whole page, in pixels (0 = no side scroll). */
async function pageOverflow(page: Page): Promise<number> {
  // Via the <html> locator: the e2e tsconfig has no DOM lib for `document`.
  return page.locator("html").evaluate((el) => el.scrollWidth - el.clientWidth);
}

for (const viewport of [
  { width: 800, height: 900 },
  { width: 375, height: 812 },
]) {
  for (const theme of ["light", "dark"] as const) {
    test(`indexed files view works at ${viewport.width} px (${theme})`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.addInitScript((chosen) => {
        localStorage.setItem("copilot_settings", JSON.stringify({ version: 2, theme: chosen }));
      }, theme);
      const log = await installFakeBackend(
        page,
        { answer: "unused", sources: [] },
        { indexedFiles: [{ file_path: DEEP_PATH, passages: 25, has_wiki_page: true }] },
      );
      await page.goto("/");

      // Upload first: the view must show the new file without a reload.
      await uploadDoc(page);
      await expect(page.getByText(/^1 added/)).toBeVisible();
      await page.getByRole("button", { name: "Hide artifacts" }).click();

      await page.getByRole("button", { name: "Open menu" }).click();
      await page.getByRole("button", { name: /Indexed files/ }).click();

      const panel = page.getByTestId("indexed-files-panel");
      await expect(panel.getByRole("heading", { name: "Indexed files" })).toBeVisible();
      // Colours come from theme tokens (one class, two palettes): check the
      // class and that it resolves to this theme's surface colour.
      await expect(panel).toHaveClass(/\bbg-surface\b/);
      await expect(panel).toHaveCSS(
        "background-color",
        theme === "dark" ? "rgb(13, 19, 20)" : "rgb(244, 246, 246)",
      );
      await expect(panel.getByText("2 files, 28 passages, wiki up to date")).toBeVisible();
      const files = panel.getByRole("list", { name: "Indexed files" }).getByRole("listitem");
      await expect(files).toHaveCount(2);
      await expect(files.filter({ hasText: UPLOADED })).toContainText("3 passages");
      await expect(files.filter({ hasText: DEEP_PATH })).toContainText("Wiki page");
      expect(await pageOverflow(page)).toBe(0);

      await panel.getByRole("button", { name: new RegExp(DEEP_PATH) }).click();
      const heading = panel.getByRole("heading", { name: DEEP_PATH });
      await expect(heading).toBeVisible();
      // The full path wraps instead of being clipped.
      expect(await heading.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      const passages = panel.getByRole("list", { name: "Passages" }).getByRole("listitem");
      await expect(passages).toHaveCount(20);
      await expect(passages.first()).toContainText("Passage 1 of 25");
      await expect(panel.getByText("Showing 20 of 25 passages")).toBeVisible();

      await panel.getByRole("button", { name: "Load more passages" }).click();
      await expect(passages).toHaveCount(25);
      await expect(passages.last()).toContainText(`Passage 25 of ${DEEP_PATH}.`);
      await expect(panel.getByRole("button", { name: "Load more passages" })).toHaveCount(0);
      expect(await pageOverflow(page)).toBe(0);

      await panel.getByRole("button", { name: "All files" }).click();
      await expect(files).toHaveCount(2);
      expect(log.unexpected).toEqual([]);
    });
  }
}
