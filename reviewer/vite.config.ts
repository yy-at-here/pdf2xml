import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { reviewApiPlugin } from './server/plugin'

export default defineConfig({
  plugins: [react(), tailwindcss(), reviewApiPlugin()],
  server: {
    host: '127.0.0.1',
    port: 5180,
  },
  preview: {
    host: '127.0.0.1',
    port: 5180,
  },
})
