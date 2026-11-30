import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests/screen',
  timeout: 15_000,
  retries: 0,
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:4173',
    browserName: 'chromium',
    viewport: { width: 375, height: 812 },
    // Questions may contain personal information; do not retain trace/video by default.
    trace: 'off',
    screenshot: 'off',
    video: 'off',
  },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port 4173 --strictPort',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: false,
    timeout: 20_000,
    env: {
      VITE_API_BASE_URL: 'http://127.0.0.1:8000',
      VITE_SUPABASE_URL: '',
      VITE_SUPABASE_PUBLISHABLE_KEY: '',
    },
  },
})
