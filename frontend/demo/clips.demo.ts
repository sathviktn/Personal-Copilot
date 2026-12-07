/**
 * The front-page clips and stills (#279), recorded against the real app.
 *
 * Run only by `make demo-media` (`scripts/demo_media.py`), which starts a
 * throwaway backend with the real local model and an empty database, copies
 * the sample documents to `DEMO_DOCS_FOLDER`, and converts the videos this
 * spec saves into GIFs. Nothing here is faked: every answer is the model's.
 *
 * Clips run in order, because each builds on the last:
 *   1. add-and-inspect — add the sample folder, watch it index, open
 *      Indexed files;
 *   2. hero — ask, the answer streams in, open the cited file's passages;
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

import { CLIP_SIZE, RAW_DIR, finishClip, lightContext, startClip, waitCut } from "./clip";
import type { Clip } from "./clip";

/** The temporary copy of the samples; edited by the stays-current clip. */
const DOCS_FOLDER = process.env.DEMO_DOCS_FOLDER ?? "";
/** Throwaway admin value for this run; typed into a password field, never shown. */
const ADMIN_VALUE = process.env.DEMO_ADMIN_VALUE ?? "";

const SOURCE_NAME = "Sample documents";
const HERO_QUESTION = "When does my car insurance renew?";
const REFUSAL_QUESTION = "What is my dentist's phone number?";
const CURRENT_QUESTION = "Which day do I water the monstera?";
/** The edit the stays-current clip makes to its temporary copy. */
const PLANT_NOTE = "home/plants.md";
const BEFORE = "The monstera is watered every Wednesday.";
const AFTER = "The monstera is watered every Friday.";

/** Delay between typed characters: an unhurried typist, never sped up. */
const TYPE_DELAY_MS = 45;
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
  await clip.page.getByRole("button", { name: /Indexed files/ }).first().click();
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
  await page.getByRole("button", { name: "Sources", exact: true }).first().click();
  await typeInto(page.getByPlaceholder("Name (e.g. Work notes)"), SOURCE_NAME);
  await typeInto(page.getByPlaceholder("Absolute folder path"), DOCS_FOLDER);
  await page.getByRole("button", { name: "Add source" }).click();
  await waitForSync(clip);
  await page.waitForTimeout(1200);
  const panel = await openIndexedFiles(clip);
  await expect(panel.getByRole("list", { name: "Indexed files" }).getByRole("listitem")).toHaveCount(10);
  await finishClip(clip, 2500);
});

test("hero", async ({ browser }) => {
  const clip = await startClip(browser, "hero");
  await ask(clip, HERO_QUESTION);
  await clip.page.waitForTimeout(1800);
  const panel = await openIndexedFiles(clip);
  await panel.getByRole("button", { name: /car-insurance\.md/ }).click();
  await expect(panel.getByRole("list", { name: "Passages" }).getByRole("listitem").first()).toBeVisible();
  await finishClip(clip, 2500);
});

test("refusal", async ({ browser }) => {
  const clip = await startClip(browser, "refusal", true);
  await ask(clip, REFUSAL_QUESTION);
  await finishClip(clip, 2500);
});

test("stays-current", async ({ browser }) => {
  const notePath = join(DOCS_FOLDER, PLANT_NOTE);
  const original = readFileSync(notePath, "utf-8");
  expect(original).toContain(BEFORE);
  const clip = await startClip(browser, "stays-current", true);
  const page = clip.page;
  await ask(clip, CURRENT_QUESTION);
  await page.waitForTimeout(400);
  // Edit the temporary copy (never the tracked sample), then refresh the source.
  writeFileSync(notePath, original.replace(BEFORE, AFTER));
  await page.getByRole("button", { name: "Sources", exact: true }).first().click();
  await page.getByRole("button", { name: `Refresh ${SOURCE_NAME}` }).click();
  await waitForSync(clip);
  await page.waitForTimeout(600); // show the finished sync before going back
  await page.getByRole("button", { name: "Close sources" }).click();
  await ask(clip, CURRENT_QUESTION);
  await finishClip(clip, 1600);
});

test("answer-trace still", async ({ browser }) => {
  const context = await lightContext(browser, CLIP_SIZE);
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
  await page.screenshot({ path: join(RAW_DIR, "answer-trace.png") });
  await context.close();
});

test("social preview still", async ({ browser }) => {
  const context = await lightContext(browser, { width: 1280, height: 640 });
  const page = await context.newPage();
  await page.goto("/");
  await page.getByRole("button", { name: /car insurance/ }).first().click();
  await expect(page.locator("div[aria-busy=false] .prose").first()).toHaveText(/\S/);
  await page.screenshot({ path: join(RAW_DIR, "social-preview.png") });
  await context.close();
});
