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
      "/wiki": backendTarget,
      "/watcher": backendTarget,
      "/query": backendTarget,
      "/conversations": backendTarget,
      "/sources": backendTarget,
    },
  },
  test: {
    environment: "jsdom",
  },
})
