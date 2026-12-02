import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'
export default defineConfig({
  plugins: [vue()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: {
    host: '127.0.0.1', port: 15173, strictPort: true,
    proxy: {
      '/api': { target: 'http://localhost:18002', changeOrigin: true },
      '/mock': { target: 'http://localhost:18002', changeOrigin: true },
    },
  },
})
