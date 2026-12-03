/**
 * Playwright config for the browser-level smoke test (#38).
 *
 * Load-bearing decisions:
 *   - **Backend stubbed at the HTTP boundary.** Specs install a fake
 *     backend with `page.route` (see `e2e/fakeBackend.ts`), so the run needs
 *     no FastAPI, Postgres, or Ollama and is deterministic. The real RAG
 *     path (retrieval, refusal contract, citations) is covered by the
 *     backend pytest suite and the golden-set eval; this test covers the UI
 *     wiring of ingest → ask → cited answer in a real browser.
 *   - **Own dev-server port (5185).** Never collides with the normal
 *     `npm run dev` on 5175. `VITE_API_URL` is forced empty so the app makes
 *     same-origin relative requests — even if the repo-root env file sets an
 *     absolute backend URL — which keeps the stubs CORS-free.
 *   - **Chromium only.** One engine is enough for a smoke test and keeps the
 *     browser download small.
 */
import { defineConfig, devices } from "@playwright/test";

const PORT = Number(process.env.E2E_PORT ?? 5185);

export default defineConfig({
  testDir: "./e2e",
  // `.e2e.ts` (not `.spec.ts`/`.test.ts`) so Vitest never collects these.
  testMatch: "**/*.e2e.ts",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  timeout: 30_000,
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: `npx vite --port ${PORT} --strictPort --host 127.0.0.1`,
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
    env: {
      // Process env beats Vite's env files, so these override any local
      // developer settings that would otherwise leak into the test.
      VITE_API_URL: "",
      VITE_ENABLE_GOOGLE_DRIVE: "false",
    },
  },
});
