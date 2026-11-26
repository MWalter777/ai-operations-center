import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// The UI calls the API on its own origin (/api/...); the dev server proxies
// those requests to VITE_API_PROXY_TARGET (http://api:8000 in Docker Compose).
// Set VITE_API_URL instead to call an API on another origin directly (CORS).
export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), ''), ...process.env }
  const target = env.VITE_API_PROXY_TARGET || 'http://localhost:8000'
  return {
    plugins: [react()],
    server: {
      host: true,
      port: 5173,
      strictPort: true,
      // In Docker on Windows the watcher polls (CHOKIDAR_USEPOLLING); never poll the
      // local pnpm store or build output, which made every request take seconds.
      watch: { ignored: ['**/.pnpm-store/**', '**/dist/**'] },
      proxy: {
        '/api': { target, changeOrigin: true },
        '/health': { target, changeOrigin: true },
      },
    },
  }
})
