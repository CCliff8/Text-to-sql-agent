import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const api = `http://localhost:${process.env.API_PORT || 8000}`

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/ask':    api,
      '/health': api,
      '/config': api,
    },
  },
})
