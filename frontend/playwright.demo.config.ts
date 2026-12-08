/**
 * Playwright config for the demo recorder (#279), not a test suite.
 *
 * `scripts/demo_media.py` (`make demo-media`) starts a throwaway stack —
 * real backend, real local model, sample documents — and then runs this
 * config. The spec in `demo/` drives the app like a visitor and records one
 * video per clip; the Python script turns them into GIFs.
 *
 * Load-bearing decisions:
 *   - **Separate from the e2e suite.** Its own config, folder and
 *     `.demo.ts` suffix, so `npm run test:e2e` (which reads
 *     `playwright.config.ts`, `e2e/`, `*.e2e.ts`) and Vitest never pick it up.
 *   - **No webServer.** The recorder script owns every server; this config
 *     only reads `DEMO_BASE_URL`.
 *   - **One worker, long timeout.** Clips run in order (the first one adds
 *     the folder the others ask about) and wait on a real model.
 */
import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./demo",
  testMatch: "**/*.demo.ts",
  workers: 1,
  fullyParallel: false,
  retries: 0,
  reporter: "list",
  timeout: 10 * 60_000,
  outputDir: "./node_modules/.tmp/demo-results",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.DEMO_BASE_URL,
  },
});
