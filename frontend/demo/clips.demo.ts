/**
 * The front-page clips and stills (#279), recorded against the real app.
 *
 * Run only by `make demo-media` (`scripts/demo_media.py`), which starts a
 * throwaway backend with the real local model and an empty database, copies
 * the sample documents to `DEMO_DOCS_FOLDER`, and converts the frames this
 * spec saves into GIFs. Nothing here is faked: every answer is the model's.
 *
 * Clips run in order, because each builds on the last:
 *   1. add-and-inspect — add the sample folder, watch it index, open
 *      Indexed files;
 *   2. hero — ask, the answer streams in, open the cited file's passage;
 *   3. refusal — ask what the documents do not hold;
 *   4. stays-current — ask, edit the (temporary copy of the) note, refresh
 *      the source, ask again;
 * then two stills: the answer trace on the admin page and the social
 * preview image.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";
import type { Locator } from "@playwright/test";

import { CLIP_SIZE, RAW_DIR, clickInMenu, finishClip, lightContext, startClip, waitCut } from "./clip";
import type { Clip } from "./clip";

/** The temporary copy of the samples; edited by the stays-current clip. */
const DOCS_FOLDER = process.env.DEMO_DOCS_FOLDER ?? "";
/** Throwaway admin value for this run; typed into a password field, never shown. */
const ADMIN_VALUE = process.env.DEMO_ADMIN_VALUE ?? "";

const SOURCE_NAME = "Sample documents";
// Chosen because it cites exactly one, plainly right file (#279 review): some
// questions also cite a weaker, unrelated neighbour, which reads as a wrong
// source in a first impression.
const HERO_QUESTION = "How much is my car insurance premium?";
const REFUSAL_QUESTION = "What is my dentist's phone number?";
const CURRENT_QUESTION = "Which day do I water the monstera?";
/** The edit the stays-current clip makes to its temporary copy. */
const PLANT_NOTE = "home/plants.md";
const BEFORE = "The monstera is watered every Wednesday.";
const AFTER = "The monstera is watered every Friday.";

/** Delay between typed characters: an unhurried typist, never sped up. */
const TYPE_DELAY_MS = 45;
/** How long an answer stays on screen before the clip moves on. */
const READ_ANSWER_MS = 1500;
/** The admin still is a wide page for engineers, not part of the clip frame. */
const ADMIN_SIZE = { width: 1120, height: 700 };
/**
 * The social preview: a 640x320 CSS band of the clip-sized page at 2x, i.e.
 * exactly 1280x640, with the same framing as the clips.
 */
const SOCIAL_BAND = { width: 640, height: 320 };

/** Longest wait for one answer from the local model. */
const MODEL_TIMEOUT_MS = 5 * 60_000;

test.describe.configure({ mode: "serial" });

test.beforeAll(() => {
  if (!DOCS_FOLDER || ADMIN_VALUE.length < 24) {
    throw new Error("run through `make demo-media`: DEMO_DOCS_FOLDER and DEMO_ADMIN_VALUE are unset");
  }
});

/** Type at human speed into the focused control. */
async function typeInto(field: Locator, text: string): Promise<void> {
  await field.click();
  await field.pressSequentially(text, { delay: TYPE_DELAY_MS });
}

/**
 * Ask in the composer; the wait before the first word is marked for
 * trimming, the streaming itself plays in full. Returns the answer bubble.
 */
async function ask(clip: Clip, question: string): Promise<Locator> {
  const answers = clip.page.locator("div[aria-busy]");
  const before = await answers.count();
  await typeInto(clip.page.getByPlaceholder(/Ask a question/), question);
  await clip.page.keyboard.press("Enter");
  const answer = answers.nth(before);
  await waitCut(clip, () =>
    expect(answer.locator(".prose")).toHaveText(/\S/, { timeout: MODEL_TIMEOUT_MS }),
  );
  await expect(answer).toHaveAttribute("aria-busy", "false", { timeout: MODEL_TIMEOUT_MS });
  return answer;
}

/** Open the Indexed files view from the sidebar. */
async function openIndexedFiles(clip: Clip): Promise<Locator> {
  await clickInMenu(clip.page, /Indexed files/);
  const panel = clip.page.getByTestId("indexed-files-panel");
  await expect(panel.getByRole("heading", { name: "Indexed files" })).toBeVisible();
  return panel;
}

/**
 * Wait (trimmed) until this sync has finished. Keyed on the app's own
 * "finished syncing" toast, which appears once per completed sync in this
 * context: the row's badge can still read "done" from the previous sync for
 * a moment after Refresh is clicked, so the badge alone would not prove it.
 */
async function waitForSync(clip: Clip): Promise<void> {
  const page = clip.page;
  const finished = page.getByText(`"${SOURCE_NAME}" finished syncing`, { exact: false });
  const before = await finished.count();
  const row = page.getByText(SOURCE_NAME, { exact: true }).locator("..");
  await waitCut(clip, async () => {
    await expect(finished).toHaveCount(before + 1, { timeout: MODEL_TIMEOUT_MS });
    await expect(row).toContainText("done", { timeout: MODEL_TIMEOUT_MS });
  });
}

test("add-and-inspect", async ({ browser }) => {
  const clip = await startClip(browser, "add-and-inspect");
  const page = clip.page;
  await clickInMenu(page, "Sources");
  await typeInto(page.getByPlaceholder("Name (e.g. Work notes)"), SOURCE_NAME);
  await typeInto(page.getByPlaceholder("Absolute folder path"), DOCS_FOLDER);
  await page.getByRole("button", { name: "Add source" }).click();
  await waitForSync(clip);
  await page.waitForTimeout(1200);
  const panel = await openIndexedFiles(clip);
  await expect(panel.getByRole("list", { name: "Indexed files" }).getByRole("listitem")).toHaveCount(10);
  await finishClip(clip);
});

test("hero", async ({ browser }) => {
  const clip = await startClip(browser, "hero");
  await ask(clip, HERO_QUESTION);
  await clip.page.waitForTimeout(READ_ANSWER_MS);
  const panel = await openIndexedFiles(clip);
  await panel.getByRole("button", { name: /car-insurance\.md/ }).click();
  await expect(panel.getByRole("list", { name: "Passages" }).getByRole("listitem").first()).toBeVisible();
  await finishClip(clip);
});

test("refusal", async ({ browser }) => {
  const clip = await startClip(browser, "refusal", true);
  await ask(clip, REFUSAL_QUESTION);
  await finishClip(clip);
});

test("stays-current", async ({ browser }) => {
  const notePath = join(DOCS_FOLDER, PLANT_NOTE);
  const original = readFileSync(notePath, "utf-8");
  expect(original).toContain(BEFORE);
  const clip = await startClip(browser, "stays-current", true);
  const page = clip.page;
  await ask(clip, CURRENT_QUESTION);
  await page.waitForTimeout(READ_ANSWER_MS); // the "before" answer, readable
  // Edit the temporary copy (never the tracked sample), then refresh the source.
  writeFileSync(notePath, original.replace(BEFORE, AFTER));
  await clickInMenu(page, "Sources");
  await page.getByRole("button", { name: `Refresh ${SOURCE_NAME}` }).click();
  await waitForSync(clip);
  await page.waitForTimeout(600); // show the finished sync before going back
  await page.getByRole("button", { name: "Close sources" }).click();
  await ask(clip, CURRENT_QUESTION);
  await finishClip(clip);
});

test("answer-trace still", async ({ browser }) => {
  const context = await lightContext(browser, ADMIN_SIZE);
  const page = await context.newPage();
  await page.goto("/#admin");
  await page.getByLabel("Admin token").fill(ADMIN_VALUE);
  await page.getByRole("button", { name: "Unlock" }).click();
  // The unlock form (and the typed value with it) is gone before any capture.
  await expect(page.getByLabel("Admin token")).toHaveCount(0);
  await page.getByRole("button", { name: "Traces", exact: true }).click();
  await page.getByRole("list", { name: "Trace list" }).getByRole("button", { name: /car insurance/ }).first().click();
  const trace = page.getByRole("region", { name: "Trace", exact: true });
  await expect(trace.getByRole("heading", { name: "Tier walk" })).toBeVisible();
  await expect(trace.getByRole("table")).toBeVisible();
  // End the still just after the Timings block: what follows ("Settings in
  // force") is a long single line that would be cut mid-word.
  const timings = await trace.getByRole("heading", { name: "Timings" }).locator("..").boundingBox();
  if (!timings) throw new Error("Timings block not rendered");
  const height = Math.ceil(timings.y + timings.height + 10); // under the gap to the next heading
  await page.screenshot({ path: join(RAW_DIR, "answer-trace.png"), clip: { x: 0, y: 0, width: ADMIN_SIZE.width, height } });
  await context.close();
});

test("social preview still", async ({ browser }) => {
  // The clip's viewport, not a 320-high one: that short, the chat scrolls
  // the answer away and only the citation card shows.
  const context = await lightContext(browser, CLIP_SIZE, 2);
  const page = await context.newPage();
  await page.goto("/");
  await clickInMenu(page, /car insurance premium/);
  await expect(page.locator("div[aria-busy=false] .prose").first()).toHaveText(/\S/);
  const card = page.getByText("finance/car-insurance.md").first();
  await expect(card).toBeVisible();
  await page.waitForTimeout(800); // the citation card fades in
  // The band ends just under the citation card, keeping the app header when it fits.
  const box = await card.boundingBox();
  if (!box) throw new Error("citation card not rendered");
  const y = Math.max(0, Math.ceil(box.y + box.height + 24 - SOCIAL_BAND.height));
  await page.screenshot({ path: join(RAW_DIR, "social-preview.png"), clip: { x: 0, y, ...SOCIAL_BAND } });
  await context.close();
});
