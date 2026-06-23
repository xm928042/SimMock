/**
 * Axios 实例
 *
 * 全局配置：
 *   - baseURL 留空，配合 Vite 的 /api 代理使用
 *   - 请求拦截器：自动塞入 Bearer token
 *   - 响应拦截器：401 错误统一登出
 */
import axios from 'axios'
import { ElMessage } from 'element-plus'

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
    } else {
      ElMessage.error(message)
    }

    return Promise.reject(error)
  },
)

export default api
