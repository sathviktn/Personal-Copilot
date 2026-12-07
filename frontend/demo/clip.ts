/**
 * One recorded clip for the demo recorder (#279): a fresh browser context
 * with Playwright video capture, plus a log of the stretches that were only
 * waiting.
 *
 * Load-bearing decisions:
 *   - **Clean context per clip.** No cookies, no history, light theme set
 *     through the app's own settings key, one fixed viewport: every clip has
 *     the same frame and nothing from the machine's browser.
 *   - **Marks, not edits.** The clip never speeds anything up. It writes
 *     `<name>.json` with the milliseconds (from the page's creation, which is
 *     when the video starts) that were set-up or waiting; the Python script
 *     cuts those and leaves every other frame at recorded speed.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { Browser, BrowserContext, Page } from "@playwright/test";

/** Frame size of every clip, in CSS pixels (video and GIF are the same). */
export const CLIP_SIZE = { width: 1120, height: 700 };

/** How much of each model or indexing wait stays visible, in ms. */
export const WAIT_GLIMPSE_MS = 900;

/** Folder the recorder script reads videos, marks and stills from. */
export const RAW_DIR = process.env.DEMO_RAW_DIR ?? "./node_modules/.tmp/demo-raw";

/** One stretch of the recording to cut, as written to the marks file. */
export interface CutMark {
  start_ms: number;
  end_ms: number;
  /** "wait" (model or indexing) or "lead-in" (page loading). */
  reason: string;
  /** How much of the start stays in the clip. */
  keep_ms: number;
}

/** A clip being recorded: its page and the cuts noted so far. */
export interface Clip {
  name: string;
  context: BrowserContext;
  page: Page;
  /** Milliseconds since the video started. */
  now: () => number;
  cuts: CutMark[];
}

/**
 * A browser context that starts in the light theme with no other state.
 * Shared by clips (with video) and stills (without).
 */
export async function lightContext(
  browser: Browser,
  viewport: { width: number; height: number },
  recordDir?: string,
): Promise<BrowserContext> {
  const context = await browser.newContext({
    viewport,
    deviceScaleFactor: 1,
    colorScheme: "light",
    ...(recordDir ? { recordVideo: { dir: recordDir, size: viewport } } : {}),
  });
  await context.addInitScript(() => {
    localStorage.setItem("copilot_settings", JSON.stringify({ version: 2, theme: "light" }));
  });
  return context;
}

/**
 * Start recording a clip. Loading the app (and, with `newChat`, leaving the
 * chat the app reopens for a fresh one) is marked as lead-in and cut.
 */
export async function startClip(browser: Browser, name: string, newChat = false): Promise<Clip> {
  mkdirSync(RAW_DIR, { recursive: true });
  const context = await lightContext(browser, CLIP_SIZE, join(RAW_DIR, `${name}-video`));
  const page = await context.newPage();
  const started = Date.now();
  const clip: Clip = { name, context, page, now: () => Date.now() - started, cuts: [] };
  await page.goto("/");
  await page.getByRole("heading", { name: "Personal Copilot" }).first().waitFor();
  if (newChat) await page.getByRole("button", { name: "New chat" }).first().click();
  await page.waitForTimeout(400); // let the first poll settle so the frame is stable
  clip.cuts.push({ start_ms: 0, end_ms: clip.now(), reason: "lead-in", keep_ms: 0 });
  return clip;
}

/** Run `action` and mark its whole duration as a wait (all but a glimpse is cut). */
export async function waitCut(clip: Clip, action: () => Promise<unknown>): Promise<void> {
  const start = clip.now();
  await action();
  clip.cuts.push({ start_ms: start, end_ms: clip.now(), reason: "wait", keep_ms: WAIT_GLIMPSE_MS });
}

/** Stop recording: save `<name>.webm` and `<name>.json` into {@link RAW_DIR}. */
export async function finishClip(clip: Clip, holdMs = 1500): Promise<void> {
  await clip.page.waitForTimeout(holdMs); // let the viewer read the last frame
  const end_ms = clip.now();
  const video = clip.page.video();
  await clip.context.close();
  if (!video) throw new Error(`clip ${clip.name} has no video`);
  await video.saveAs(join(RAW_DIR, `${clip.name}.webm`));
  writeFileSync(join(RAW_DIR, `${clip.name}.json`), JSON.stringify({ end_ms, cuts: clip.cuts }, null, 2));
}
