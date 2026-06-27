import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

/**
 * Vite 配置
 *
 * 关键点：
 * - server.proxy 把 /api 转发到本地后端，避免开发态跨域
 * - @/ 别名指向 src，方便深层目录引用
 * - 把所有「非前端路由 / 非 Vite 资源」的根路径都代理给后端 8000，
 *   这样 mock URL（形如 http://localhost:5173/{project_code}/{path}）
 *   也能直接在浏览器里跑，省去给用户解释「前端 5173 / 后端 8000 两个端口」
 *   的认知负担
 */

// 前端实际路由前缀；命中这些的请求绝对不能代理到后端，否则会把
// /login 等页面打到 8000 拿不到 HTML。
const FRONTEND_PATH_PREFIXES = [
  '/login',
  '/projects',
  '/users',
  '/audit',
  '/api',         // 已被下面单独 /api 代理处理；这里列出避免被 mock 兜底逻辑误吞
  '/@vite',
  '/@fs',
  '/@id',
  '/src',
  '/node_modules',
  '/favicon',
  '/__open-in-editor',
  '/__inspect',
]

function isFrontendPath(path: string): boolean {
  if (path === '/' || path === '') return true
  return FRONTEND_PATH_PREFIXES.some(
    (p) => path === p || path.startsWith(p + '/') || path.startsWith(p + '?'),
  )
}

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
 server: {
    host: '0.0.0.0',
   port: 5173,
    proxy: {
      // 前端开发时所有 /api 请求都打到本地后端，免去 CORS 配置
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      // Mock 兜底代理：除了前端路由 / Vite 内部资源，其它根路径都转给后端
      //
      // 用 '/' 当 key 配合 bypass：bypass 返回 string 表示「不走代理，自己处理」
      // 让 Vite 的常规 SPA fallback 接管那些请求；
      // 返回 null/undefined 表示「按 target 转发」。
      '/': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        bypass(req) {
          const url = req.url || '/'
          // 必须是 GET 才考虑 SPA fallback；POST/PUT/DELETE 等业务请求
          // 不可能是访问前端页面，原样转发到后端最安全
          const isGet = (req.method || 'GET').toUpperCase() === 'GET'
          if (isGet && isFrontendPath(url)) {
            return req.url
          }
          // 其它一律代理到 8000（mock 接口、可能的 admin 接口等）
          return undefined
        },
      },
    },
  },
})
