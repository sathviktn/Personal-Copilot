/**
 * Responsive shell check (#159): the core flow at tablet and phone widths.
 *
 * Runs ingest → ask → cited answer against the fake backend at 800 px and
 * 390 px, then asserts what made the narrow layout unusable before:
 *
 * - no horizontal page scroll (the shell used to force `min-width: 1024px`);
 * - the citation's file name is shown in full, not clipped to "a…";
 * - the composer is wide enough for its placeholder on one line.
 *
 * Below `xl` the Artifacts pane opens as an overlay when an upload starts,
 * so the spec closes it before asking — the same thing a user would do.
 * The sidebar is a drawer here; the spec opens it once to prove it's
 * reachable and that Upcoming stays hidden while Gmail is off (404).
 */
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { installFakeBackend } from "./fakeBackend";

const DOC_NAME = "kubernetes-notes.md";
const ANSWER = "A pod is the smallest deployable unit in Kubernetes.";

/** Upload one markdown file through the composer's ingest menu. */
async function uploadDoc(page: Page) {
  await page.getByRole("button", { name: "Ingest into this chat" }).click();
  const chooserPromise = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Upload files" }).click();
  const chooser = await chooserPromise;
  await chooser.setFiles({
    name: DOC_NAME,
    mimeType: "text/markdown",
    buffer: Buffer.from("# Kubernetes\n\nA pod is the smallest deployable unit.\n"),
  });
}

for (const viewport of [
  { width: 800, height: 900 },
  { width: 390, height: 844 },
]) {
  test(`core flow is usable at ${viewport.width} px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const log = await installFakeBackend(page, {
      answer: ANSWER,
      sources: [{ file_path: `notes/${DOC_NAME}`, score: 0.92, namespace: "raw" }],
    });
    await page.goto("/");

    // Sidebar is a drawer behind the menu button; Upcoming is hidden.
    await page.getByRole("button", { name: "Open menu" }).click();
    await expect(page.getByRole("heading", { name: "Knowledge base" })).toBeVisible();
    await expect(page.getByRole("button", { name: /Upcoming/ })).toHaveCount(0);
    // Tap the backdrop beside the drawer (its centre is under the drawer).
    await page
      .getByRole("button", { name: "Close menu" })
      .click({ position: { x: viewport.width - 20, y: viewport.height / 2 } });

    // Uploading opens the Artifacts pane (as an overlay at these widths).
    await uploadDoc(page);
    // Regex, not the full header: its "failed" wording is changing (#160).
    await expect(page.getByText(/^1 added/)).toBeVisible();
    await page.getByRole("button", { name: "Hide artifacts" }).click();

    const composer = page.getByPlaceholder(/Ask a question/);
    // One line: the placeholder fits without the textarea needing to scroll.
    const lines = await composer.evaluate(
      (el) => el.scrollHeight <= el.clientHeight,
    );
    expect(lines).toBe(true);

    await composer.fill("What is a pod?");
    await composer.press("Enter");
    await expect(page.getByText(ANSWER)).toBeVisible();

    // The citation's file name renders in full (not ellipsised).
    const name = page.getByRole("main").getByText(DOC_NAME, { exact: true });
    await expect(name).toBeVisible();
    const clipped = await name.evaluate((el) => el.scrollWidth > el.clientWidth);
    expect(clipped).toBe(false);

    // No horizontal page scroll.
    // Via the <html> locator: the e2e tsconfig has no DOM lib for `document`.
    const overflow = await page
      .locator("html")
      .evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(overflow).toBe(0);
    expect(log.unexpected).toEqual([]);
  });
}
