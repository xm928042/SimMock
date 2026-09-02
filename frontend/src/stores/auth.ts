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

const STORAGE_KEY = 'mockapi:token'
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
   */
  function setToken(newToken: string, remember = true) {
    token.value = newToken
    try {
      localStorage.removeItem(STORAGE_KEY)
      sessionStorage.removeItem(STORAGE_KEY)
      ;(remember ? localStorage : sessionStorage).setItem(STORAGE_KEY, newToken)
    } catch {
      // storage 不可用（隐私/受限模式）时仅保留内存 token，不影响登录
    }
  }

  /** 登出：清理本地 token + user，回到登录页 */
  function logout() {
    token.value = null
    user.value = null
    localStorage.removeItem(STORAGE_KEY)
    localStorage.removeItem(OLD_STORAGE_KEY)
    sessionStorage.removeItem(STORAGE_KEY)
    // 注意：这里用 `window.location` 替换而不是 router.push，
    // 因为 router 实例可能还没初始化好（在 beforeEach 中调用时）
    window.location.href = '/login'
  }

  /** 拉取当前用户信息，填充 user 字段 */
  async function fetchUser() {
    if (!token.value) {
      user.value = null
      return
    }
    try {
      const res = await api.get('/api/v1/users/me')
      user.value = res.data
    } catch {
      // 获取失败意味着 token 已失效，直接登出
      logout()
    }
  }

  return {
    token,
    user,
    setToken,
    logout,
    fetchUser,
  }
})
