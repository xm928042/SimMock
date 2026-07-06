import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

/**
 * Vite 开发服务器配置（方案 B）。
 *
 * 后端两条主路由：
 *   /api/*   ← 管理后台接口
 *   /mock/*  ← Mock 引擎
 * 前端 dev 时通过下面两条 proxy 把它们转给 8000，避免 CORS 与端口切换的困扰。
 *
 * 前端 SPA 自己的路由（/login /projects /users /audit /help ...）在 5173
 * 内部直接命中 index.html，不需要代理。所以不再使用「根路径 fallback 代理 +
 * 前端路径白名单」的策略，新增前端页面 0 维护成本。
 */
export default defineConfig({
  plugins: [vue()],
  build: {
    target: "es2020",
    // 关闭 CSS 代码分片：所有 CSS 合并到单个文件，避免低版本浏览器
    // 动态加载 chunk CSS 时报 "Unable to preload css" 错误
    cssCodeSplit: false,
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/mock': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
