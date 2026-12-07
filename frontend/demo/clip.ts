/**
 * One recorded clip for the demo recorder (#279): a fresh browser context,
 * a stream of timestamped screenshots of it, and a log of the stretches that
 * were only waiting.
 *
 * Load-bearing decisions:
 *   - **Clean context per clip.** No cookies, no history, light theme set
 *     through the app's own settings key, one fixed viewport: every clip has
 *     the same frame and nothing from the machine's browser.
 *   - **Frames at device pixels.** The page is 640x480 CSS pixels (below the
 *     app's `lg` breakpoint, so the sidebar is a drawer and the question,
 *     answer and sources fill the frame) rendered at 1.5x. A loop takes
 *     Playwright screenshots back to back (960x720 PNGs, typing caret shown)
 *     and notes when each was taken. Playwright's video and Chrome's
 *     screencast were tried first: both deliver CSS pixels, so text came out
 *     small.
 *   - **Marks, not edits.** The clip never speeds anything up. It writes
 *     `<name>.json` with its frames and the milliseconds (from the start of
 *     the capture) that were set-up or waiting; the Python script cuts
 *     those and shows every other moment at recorded speed.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { Browser, BrowserContext, Page } from "@playwright/test";

/** Layout size of every clip, in CSS pixels. */
export const CLIP_SIZE = { width: 640, height: 480 };

/** Device pixels per CSS pixel: frames (and GIFs) are 960x720. */
export const CLIP_SCALE = 1.5;

/** How long every clip holds its last frame before the GIF loops. */
export const FINAL_HOLD_MS = 2000;

/** How much of each model or indexing wait stays visible, in ms. */
export const WAIT_GLIMPSE_MS = 900;

/** Folder the recorder script reads frames, marks and stills from. */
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

/** One captured frame: its file (relative to {@link RAW_DIR}) and capture time. */
export interface FrameMark {
  file: string;
  t_ms: number;
}

/** A clip being recorded: its page, its capture loop, and what it noted so far. */
export interface Clip {
  name: string;
  context: BrowserContext;
  page: Page;
  /** Stops the capture loop once its current screenshot is saved. */
  stopCapture: () => Promise<void>;
  /** Milliseconds since the capture started. */
  now: () => number;
  cuts: CutMark[];
  frames: FrameMark[];
}

/**
 * A browser context that starts in the light theme with no other state.
 * Shared by clips and stills; `scale` is the device pixel ratio.
 */
export async function lightContext(
  browser: Browser,
  viewport: { width: number; height: number },
  scale = 1,
): Promise<BrowserContext> {
  const context = await browser.newContext({ viewport, deviceScaleFactor: scale, colorScheme: "light" });
  // Source text, not a function: the node tsconfig has no DOM types.
  const settings = JSON.stringify(JSON.stringify({ version: 2, theme: "light" }));
  await context.addInitScript({ content: `localStorage.setItem("copilot_settings", ${settings});` });
  return context;
}

/**
 * Take screenshots of `page` back to back until stopped: each is written to
 * `<RAW_DIR>/<name>-frames/` and listed in `frames` with the time it was
 * requested. Returns the function that stops the loop.
 */
function startCapture(page: Page, name: string, frames: FrameMark[], started: number): () => Promise<void> {
  const folder = `${name}-frames`;
  mkdirSync(join(RAW_DIR, folder), { recursive: true });
  let running = true;
  const loop = (async () => {
    while (running) {
      const t_ms = Date.now() - started;
      try {
        // caret "initial": show the typing cursor; the default hides it.
        const png = await page.screenshot({ caret: "initial", animations: "allow", timeout: 2000 });
        const file = join(folder, `${String(frames.length).padStart(5, "0")}.png`);
        writeFileSync(join(RAW_DIR, file), png);
        frames.push({ file, t_ms });
      } catch {
        // Mid-navigation or closing: wait a moment and try again (or stop).
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
    }
  })();
  return async () => {
    running = false;
    await loop;
  };
}

/**
 * Start recording a clip. Loading the app (and, with `newChat`, leaving the
 * chat the app reopens for a fresh one) is marked as lead-in and cut.
 */
export async function startClip(browser: Browser, name: string, newChat = false): Promise<Clip> {
  const context = await lightContext(browser, CLIP_SIZE, CLIP_SCALE);
  const page = await context.newPage();
  const started = Date.now();
  const frames: FrameMark[] = [];
  await page.goto("/");
  await page.getByPlaceholder(/Ask a question/).waitFor();
  // Capture starts only once the app is up: a screenshot of the blank page
  // before navigation hangs until its timeout and loses the clip's opening.
  const stopCapture = startCapture(page, name, frames, started);
  const clip: Clip = { name, context, page, stopCapture, now: () => Date.now() - started, cuts: [], frames };
  if (newChat) await clickInMenu(page, "New chat");
  await page.waitForTimeout(400); // let the first poll settle so the frame is stable
  clip.cuts.push({ start_ms: 0, end_ms: clip.now(), reason: "lead-in", keep_ms: 0 });
  return clip;
}

/**
 * Click a sidebar control. At the clip width the sidebar is a drawer, so it
 * is opened first when its "Open menu" button is showing.
 */
export async function clickInMenu(page: Page, name: string | RegExp): Promise<void> {
  const open = page.getByRole("button", { name: "Open menu" });
  if (await open.isVisible()) await open.click();
  const exact = typeof name === "string";
  await page.getByRole("button", { name, exact }).first().click();
}

/** Run `action` and mark its whole duration as a wait (all but a glimpse is cut). */
export async function waitCut(clip: Clip, action: () => Promise<unknown>): Promise<void> {
  const start = clip.now();
  await action();
  clip.cuts.push({ start_ms: start, end_ms: clip.now(), reason: "wait", keep_ms: WAIT_GLIMPSE_MS });
}

/** Stop recording: write `<name>.json` (frames and cuts) into {@link RAW_DIR}. */
export async function finishClip(clip: Clip, holdMs = FINAL_HOLD_MS): Promise<void> {
  await clip.page.waitForTimeout(holdMs); // let the viewer read the last frame
  const end_ms = clip.now();
  await clip.stopCapture();
  await clip.context.close();
  if (clip.frames.length === 0) throw new Error(`clip ${clip.name} captured no frames`);
  const marks = { end_ms, cuts: clip.cuts, frames: clip.frames };
  writeFileSync(join(RAW_DIR, `${clip.name}.json`), JSON.stringify(marks, null, 2));
}
