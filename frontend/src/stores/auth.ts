/**
 * Pinia Auth Store - 管理登录状态与用户信息
 *
 * 设计要点：
 *   - token 持久化到 localStorage，刷新页面无需重新登录
 *   - 登出时清理 token 并跳转到登录页
 *   - user 信息由 GET /api/v1/users/me 填充
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'

import api from '@/api/client'
import { clearLastRequestPrefetch } from '@/api/logs'
import { syncLocaleFromUser } from '@/locales'
import {
  LOGIN_NAV_SWEEP_PREFIXES,
  sweepUiStateForLogout,
} from '@/utils/logoutSweep'
import { clearTemplateModelPool } from '@/utils/monacoModelPool'
import { clearApiDetailCache, clearPreviewResultCache } from '@/utils/apiDetailCache'

const STORAGE_KEY = 'simmock:token'
/** V1 旧 key，用于用户升级时自动迁移，防止升级后登录态丢失 */
const OLD_STORAGE_KEY = 'mockplant:token'

export const useAuthStore = defineStore('auth', () => {
  // 尝试从 localStorage 读取 token，没有则为空
    /** 初始化时先尝试新 key，未命中则回退旧 key 并迁移 */
  function loadToken(): string | null {
    try {
      const t = localStorage.getItem(STORAGE_KEY) || sessionStorage.getItem(STORAGE_KEY)
      if (t) return t
      const old = localStorage.getItem(OLD_STORAGE_KEY)
      if (old) {
        localStorage.setItem(STORAGE_KEY, old)
        localStorage.removeItem(OLD_STORAGE_KEY)
        return old
      }
    } catch {
      // storage 不可用（隐私/受限模式）时按未登录处理，不让 store 初始化崩溃
    }
    return null
  }

  const token = ref<string | null>(loadToken())
  // 当前用户信息，初始为空（登录后调用 fetchUser 获取）
  const user = ref<any>(null)

  /**
   * 设置 token：remember=true 持久到 localStorage（刷新/回访不重登）；
   * remember=false 仅存 sessionStorage（关闭页面即退出）
   *
   * 登录成功也是换号的入口：上一个账号（可能未登出就被顶掉/关浏览器）留在
   * localStorage 的**导航记忆**（上次看的接口、最后项目）必须在这里清，否则
   * 新账号会还原出旧账号的选择。只清导航记忆——语言/记住的用户名是设备级
   * 偏好，同账号重登不该丢。见 utils/logoutSweep.ts 的案例记录。
   */
  function setToken(newToken: string, remember = true) {
    sweepUiStateForLogout(LOGIN_NAV_SWEEP_PREFIXES)
    token.value = newToken
    try {
      localStorage.removeItem(STORAGE_KEY)
      sessionStorage.removeItem(STORAGE_KEY)
      ;(remember ? localStorage : sessionStorage).setItem(STORAGE_KEY, newToken)
    } catch {
      // storage 不可用（隐私/受限模式）时仅保留内存 token，不影响登录
    }
  }

  /**
   * 仅原地替换当前会话 token（例如本人改密后服务端递增 session_version 并返回新 token）。
   * 保持原 storage 归属（localStorage / sessionStorage）与导航/工作台状态不清扫。
   */
  function replaceToken(newToken: string) {
    token.value = newToken
    try {
      const hasLocal = Boolean(localStorage.getItem(STORAGE_KEY))
      const hasSession = Boolean(sessionStorage.getItem(STORAGE_KEY))
      if (hasSession && !hasLocal) {
        sessionStorage.setItem(STORAGE_KEY, newToken)
      } else if (hasLocal) {
        localStorage.setItem(STORAGE_KEY, newToken)
      }
    } catch {
      // storage 不可用时仅更新内存 token
    }
  }

  /** 登出：清理本地 token + UI 状态 + user，回到登录页 */
  function logout() {
    token.value = null
    user.value = null
    // 只清 token 不够：simmock.workbench.sel.* / rail.lastProject 等 UI 状态
    // 键跨账号存活，换号后侧栏「工作台」会还原出上一个账号的接口 id → 404。
    // sweepUiStateForLogout 内部会清两个 storage 的 token 键（含 mockplant:token）。
    sweepUiStateForLogout()
    clearTemplateModelPool()
    clearApiDetailCache()
    clearPreviewResultCache()
    clearLastRequestPrefetch()
    // 注意：这里用 `window.location` 替换而不是 router.push，
    // 因为 router 实例可能还没初始化好（在 beforeEach 中调用时）
    window.location.href = '/login'
  }

  /* 并发去重槽：首屏 main.ts 与路由守卫（requiresAdmin）会同时要用户信息，
     各自 fetchUser → 每次刷新都在网络面板里看到 2 个 GET /users/me。
     共享在途 Promise；请求结束即清空，显式刷新（改资料后）仍会真请求。 */
  let fetchUserInflight: Promise<void> | null = null

  /**
   * 拉取当前用户信息，填充 user 字段。
   *
   * ⚠️ 失败不等于 token 失效：网络抖动 / 后端 5xx 也会走到 catch。
   * 起 logout() 清全部 simmock 前缀键（语言、记住用户名、导航记忆），
   * 「任何错误都登出」的代价被放大，还会用 `/login` 覆盖拦截器刚设置的
   * `?reason=expired`。常规 401 由 api/client.ts 拦截器统一 sweep + 跳转；
   * 登录页内拦截器按设计不跳转（避免输错密码循环跳），只在这里兜底那一条。
   */
  async function fetchUser() {
    if (!token.value) {
      user.value = null
      return
    }
    if (fetchUserInflight) return fetchUserInflight
    fetchUserInflight = (async () => {
      try {
        const res = await api.get('/api/v1/users/me')
        user.value = res.data
        syncLocaleFromUser(res.data)
      } catch (e) {
        const status = (e as { response?: { status?: number } })?.response?.status
        if (status === 401 && window.location.pathname.startsWith('/login')) {
          logout()
        }
      } finally {
        fetchUserInflight = null
      }
    })()
    return fetchUserInflight
  }

  return {
    token,
    user,
    setToken,
    replaceToken,
    logout,
    fetchUser,
  }
})
