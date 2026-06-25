/**
 * 鉴权相关接口封装
 */
import api from './client'

export interface LoginPayload {
  username: string
  password: string
}

export interface LoginResponse {
  access_token: string
  token_type: string
}

/** 用户登录 */
export function login(payload: LoginPayload) {
  return api.post<LoginResponse>('/api/v1/auth/login', payload)
}

/** 获取当前登录用户信息 */
export function getCurrentUser() {
  return api.get('/api/v1/users/me')
}

/** 修改当前用户密码 */
export function changePassword(old_password: string, new_password: string) {
  return api.put('/api/v1/users/me/password', { old_password, new_password })
}

/**
 * 创建新用户。后端要求当前已登录用户身份。
 * V1 没有 admin 角色概念，谁登录上都可以建人 - 实际部署时按约定即可。
 */
export function createUser(username: string, password: string) {
  return api.post('/api/v1/users', { username, password })
}
