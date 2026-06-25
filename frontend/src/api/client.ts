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

// 响应拦截器：
// - 业务页里的 401：token 失效，清本地状态并跳回登录页（不弹 toast，避免和登录页提示重复）
// - 登录页里的 401（输错密码）：必须弹 toast，否则用户毫无感知
// - 其它非 2xx：默认弹 ElMessage；config.silent=true 时跳过
// 后端错误体兼容 {message} / {detail} / 纯字符串三种形态
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error?.response?.status
    const data = error?.response?.data
    const message =
      data?.message ||
      data?.detail ||
      (typeof data === 'string' ? data : '') ||
      error?.message ||
      '请求失败，请稍后再试'

    const onLoginPage = window.location.pathname.startsWith('/login')

    if (status === 401 && !onLoginPage) {
      localStorage.removeItem('mockplant:token')
      window.location.href = '/login'
    } else if (!error?.config?.silent) {
      ElMessage.error(message)
    }

    return Promise.reject(error)
  },
)

export default api
