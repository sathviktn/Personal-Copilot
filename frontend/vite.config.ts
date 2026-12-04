/// <reference types="vitest/config" />

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const backendTarget = "http://127.0.0.1:8000"

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Read .env from the repo root so VITE_API_URL lives alongside the
  // backend's env vars.
  envDir: "../",
  server: {
    port: 5175,
    strictPort: true,
    proxy: {
      "/health": backendTarget,
      "/ingest": backendTarget,
      "/google-drive": backendTarget,
      "/gmail": backendTarget,
      "/wiki": backendTarget,
      "/watcher": backendTarget,
      // Streamed answers (#167). Listed before "/query" (which would also
      // match) to document it: http-proxy pipes each chunk through as it
      // arrives and the dev server never compresses proxied responses, so
      // tokens reach the browser unbuffered. The backend also sends
      // `X-Accel-Buffering: no` and `Cache-Control: no-cache`.
      "/query/stream": backendTarget,
      "/query": backendTarget,
      "/conversations": backendTarget,
      "/sources": backendTarget,
      // Read-only "Indexed files" view (#183).
      "/knowledge": backendTarget,
      "/reminders": backendTarget,
      // System API for the owner's admin page (#185). The page itself lives
      // at the URL fragment `#admin`, which never reaches the dev server, so
      // this prefix only ever carries API calls.
      "/admin": backendTarget,
    },
  },
  test: {
    environment: "jsdom",
    // Vitest stubs CSS imports to "" by default; the design-token test reads
    // index.css as raw text (`?raw`) to check contrast, so let that one through.
    css: { include: [/index\.css/] },
    // `npm run test` passes --coverage so CI logs a per-file table (#34).
    // Report-only for now: no thresholds until the untested modules
    // (SettingsPage, GoogleDriveModal, ArtifactPanel, …) have tests.
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/main.tsx"],
      reporter: ["text", "text-summary"],
    },
  },
})
