/**
 * Axios 实例
 *
 * 全局配置：
 *   - baseURL 留空，配合 Vite 的 /api 代理使用
 *   - 请求拦截器：自动塞入 Bearer token
 *   - 响应拦截器：401 错误统一登出 / 其他错误默认弹 ElMessage
 *
 * 业务方如果需要"自己处理错误展示"，传 ``{ silent: true }`` 即可：
 *   axios.post('/x', body, { silent: true })
 * 拦截器不会再弹默认 message，但仍会 reject 给业务。
 */
import axios, { type AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'

declare module 'axios' {
  // 给 axios 的 config 扩一个布尔字段，让 TS 端能识别
  export interface AxiosRequestConfig {
    silent?: boolean
  }
}

const api = axios.create({
  baseURL: '',
  timeout: 30000,
})

// 请求拦截器：每次请求自动带上 token（如果有）
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('mockplant:token')
  if (token) {
    config.headers = config.headers || {}
    config.headers['Authorization'] = `Bearer ${token}`
  }
  return config
})

// 响应拦截器：401 强制登出；非 2xx 弹一个提示
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error?.response?.status
    const message =
      error?.response?.data?.message ||
      error?.message ||
      '请求失败，请稍后再试'

    if (status === 401) {
      // token 失效，清掉本地状态，跳回登录页
      localStorage.removeItem('mockplant:token')
      if (!window.location.pathname.startsWith('/login')) {
        window.location.href = '/login'
      }
    } else if (!error?.config?.silent) {
      ElMessage.error(message)
    }

    return Promise.reject(error)
  },
)

export default api
