import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Read .env from the repo root so VITE_DEFAULT_FOLDER and VITE_API_URL
  // live in one place alongside the backend's env vars.
  envDir: "../",
})
