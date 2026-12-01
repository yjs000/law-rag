import { defineConfig } from '@playwright/test'

const port = Number(process.env.LAW_RAG_SCREEN_PORT ?? 4173)
if (!Number.isInteger(port) || port < 1024 || port > 65535)
  throw new Error('Invalid screen test port')
const baseURL = `http://127.0.0.1:${port}`

export default defineConfig({
  testDir: './tests/screen',
  timeout: 15_000,
  retries: 0,
  workers: 1,
  use: {
    baseURL,
    browserName: 'chromium',
    viewport: { width: 375, height: 812 },
    // Questions may contain personal information; do not retain trace/video by default.
    trace: 'off',
    screenshot: 'off',
    video: 'off',
  },
  webServer: {
    command: `npm run dev -- --host 127.0.0.1 --port ${port} --strictPort`,
    url: baseURL,
    reuseExistingServer: false,
    timeout: 20_000,
    env: {
      VITE_API_BASE_URL: 'http://127.0.0.1:8000',
      VITE_SUPABASE_URL: '',
      VITE_SUPABASE_PUBLISHABLE_KEY: '',
    },
  },
})
