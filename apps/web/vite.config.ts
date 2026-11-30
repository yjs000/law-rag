import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'
import { parsePublicEnv } from './src/config/env.ts'

// https://vite.dev/config/
export default defineConfig(({ mode, command }) => {
  parsePublicEnv(
    { ...loadEnv(mode, process.cwd(), 'VITE_'), ...process.env },
    command === 'serve',
  )
  return { plugins: [react()] }
})
