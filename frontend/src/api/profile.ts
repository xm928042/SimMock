/**
 * 个人资料 API（项目 C）。
 *
 * 头像读取走 `fetchAvatarBlob`：全站鉴权只有 Bearer 头（`api/client.ts`，
 * 没有 cookie），`<img src="/api/v1/users/avatars/...">` 必然 401 —— 必须
 * axios 取 Blob → objectURL（同 assetImage.ts 的承重约定）。
 */
import api from './client'
import type { Locale } from '@/locales'

export interface MyProfile {
  id: number
  username: string
  display_name: string | null
  email: string | null
  avatar_url: string | null
  locale?: Locale | null
  is_admin: boolean
  updated_at?: string
}

export interface ProfilePatch {
  display_name?: string
  /** `null` = 清空邮箱；不传 = 不修改 */
  email?: string | null
  /** `null` = 清除（回落跟随浏览器）；`'zh-CN' | 'en'` = 显式设置 */
  locale?: Locale | null
}

export function updateMyProfile(payload: ProfilePatch) {
  return api.patch<MyProfile>('/api/v1/users/me', payload)
}

export function uploadMyAvatar(file: File | Blob) {
  const fd = new FormData()
  fd.append('file', file)
  return api.post<{ avatar_url: string }>('/api/v1/users/me/avatar', fd)
}

/**
 * 取头像字节。url 就是 `user.avatar_url`（后端算好的 `/api/v1/users/avatars/{id}`）。
 * `silent` 默认 true：头像是装饰性的，失败时回落首字母，不弹 toast。
 */
export function fetchAvatarBlob(url: string, silent = true) {
  return api.get<Blob>(url, { responseType: 'blob', silent })
}
