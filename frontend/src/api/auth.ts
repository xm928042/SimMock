/**
 * 鉴权相关接口封装
 */
import api from './client'
import { encryptField } from './crypto'

export interface LoginPayload {
  username: string
  password: string
}

export interface LoginResponse {
  access_token: string
  token_type: string
}

/**
 * 用户登录。
 * 这里显式开 silent，让登录失败的 401 不走全局拦截器的默认 toast，
 * 由 LoginView 自己 owner 错误提示——避免「全局 + 视图」两条路径
 * 都触发 toast、或互相吃掉。
 */
export async function login(payload: LoginPayload) {
  const enc = await encryptField(payload.password)
  return api.post<LoginResponse>(
    '/api/v1/auth/login',
    { username: payload.username, password_cipher: enc?.cipher, key_id: enc?.key_id },
    { silent: true },
  )
}

/** 获取当前登录用户信息 */
export function getCurrentUser() {
  return api.get('/api/v1/users/me')
}

/** 修改当前用户密码 */
export async function changePassword(old_password: string, new_password: string) {
  // 旧密码错误时后端返回 401，但那是业务错误而非 token 失效；
  // 用 skipAuthRedirect 避免被全局拦截器误判成“登录过期”而登出跳转。
  const [oldEnc, newEnc] = await Promise.all([
    encryptField(old_password),
    encryptField(new_password),
  ])
  return api.put(
    '/api/v1/users/me/password',
    {
      old_password_cipher: oldEnc?.cipher,
      new_password_cipher: newEnc?.cipher,
      key_id: oldEnc?.key_id ?? newEnc?.key_id,
    },
    { skipAuthRedirect: true },
  )
}

/**
 * 创建新用户。仅 admin 可调（后端 require_admin）。
 *
 * @param username     新账号用户名
 * @param password     初始密码（前端强度校验 + 后端强度校验）
 * @param display_name 姓名 / 显示名（可选，便于区分同名账号）
 * @param is_admin     是否为管理员（默认 false）
 */
export async function createUser(
  username: string,
  password: string,
  display_name?: string | null,
  is_admin = false,
) {
  const enc = await encryptField(password)
  return api.post('/api/v1/users', {
    username,
    password_cipher: enc?.cipher,
    key_id: enc?.key_id,
    display_name: display_name ?? null,
    is_admin,
  })
}

/* ---------- 用户管理（admin 视图用） ---------- */

/** 用户基础信息 */
export interface UserBrief {
  id: number
  username: string
  display_name?: string | null
  is_admin?: boolean
  created_at: string
}

/** 列出全部用户 */
export function listUsers() {
  return api.get<UserBrief[]>('/api/v1/users')
}

/**
 * 用户搜索 - 项目设置「添加成员」等场景里给输入框做自动联想用
 *
 * - 不要求 admin（路由层只挂 get_current_user）
 * - q 留空时返回前 N 条，便于一聚焦就有候选
 */
export function searchUsers(q: string, limit = 10) {
  return api.get<UserBrief[]>('/api/v1/users/search', {
    params: { q, limit },
  })
}

/** 管理员重置任意用户密码（不需要旧密码） */
export async function adminResetPassword(userId: number, new_password: string) {
  const enc = await encryptField(new_password)
  return api.put(`/api/v1/users/${userId}/password`, {
    new_password_cipher: enc?.cipher,
    key_id: enc?.key_id,
  })
}

/**
 * 管理员编辑用户基础信息（姓名 / 角色）
 *
 * 字段语义（对应后端 UserUpdate schema）：
 * - display_name: 传字符串 → 改为该值；传空字符串 "" → 清空；传 null/undefined → 不修改
 * - is_admin:     传布尔值 → 修改角色；传 null/undefined → 不修改
 */
export function adminUpdateUser(
  userId: number,
  patch: { display_name?: string | null; is_admin?: boolean | null },
) {
  return api.patch<UserBrief>(`/api/v1/users/${userId}`, patch)
}

/** 删除用户 */
export function deleteUser(userId: number) {
  return api.delete(`/api/v1/users/${userId}`)
}
