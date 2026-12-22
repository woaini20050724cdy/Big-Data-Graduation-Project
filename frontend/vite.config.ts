import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 构建产物由 FastAPI 直接托管（app/main.py 检测到 frontend/dist 就挂到 /）
// dev 阶段用 proxy 打到本地服务，避免 CORS 与 SSE 跨域缓冲问题
export default defineConfig({
  base: './',
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1600,
  },
})
