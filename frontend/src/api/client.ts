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
import { detailToUserText } from '@/utils/errorText'

declare module 'axios' {
  // 给 axios 的 config 扩一个布尔字段，让 TS 端能识别
  export interface AxiosRequestConfig {
    silent?: boolean
    /** 跳过 401 自动登出+跳转：用于“旧密码错误”等业务型 401，避免误登出 */
    skipAuthRedirect?: boolean
  }
}

const api = axios.create({
  baseURL: '',
  timeout: 30000,
})

// 请求拦截器：每次请求自动带上 token（如果有）。
// token 可能在 localStorage（记住我）或 sessionStorage（本次会话），两处都认。
export function loadStoredToken(): string | null {
  try {
    return localStorage.getItem('mockapi:token') || sessionStorage.getItem('mockapi:token')
  } catch {
    return null
  }
}
api.interceptors.request.use((config) => {
  const token = loadStoredToken()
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
    // 用户主动取消（如 AI 生成「停止」按钮）：不弹错误提示
    if (error?.code === 'ERR_CANCELED' || error?.name === 'CanceledError') {
      return Promise.reject(error)
    }
    const status = error?.response?.status
    const data = error?.response?.data
    // FastAPI 422 校验错误体 detail 是数组：逐条按 pydantic 的 `type` 映射成人话。
    // 两道防漏（都收在 utils/errorText.ts 里，各自有断言钉住）：
    // - 避免弹 “[object Object]”
    // - 不把 pydantic 英文原文（"Input should be less than or equal to 100"）透给用户；
    //   映射表里没有的 type 走通用兜底「参数不合法」，而不是原样透传 msg
    const detailMsg = detailToUserText(data?.detail)
    const message =
      data?.message ||
      detailMsg ||
      (typeof data === 'string' ? data : '') ||
      error?.message ||
      '请求失败，请稍后再试'

    const onLoginPage = window.location.pathname.startsWith('/login')
    const skipAuthRedirect = !!error?.config?.skipAuthRedirect

    // 401 且非“业务型 401”（如修改密码旧密码错误）才视为 token 失效 → 登出跳转
    if (status === 401 && !onLoginPage && !skipAuthRedirect) {
      try {
        localStorage.removeItem('mockapi:token')
        sessionStorage.removeItem('mockapi:token')
      } catch { /* ignore */ }
      window.location.href = '/login'
      return Promise.reject(error)
    }

    if (!error?.config?.silent) {
      ElMessage.error(message)
    }

    return Promise.reject(error)
  },
)

export default api
