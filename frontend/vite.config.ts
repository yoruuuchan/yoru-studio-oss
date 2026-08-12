import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Backend dev server (Python) runs at 127.0.0.1:8000.
// Proxy /api and /health so credentials-included fetches share the same origin during development.
// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: false,
      },
      '/health': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: false,
      },
    },
  },
})
