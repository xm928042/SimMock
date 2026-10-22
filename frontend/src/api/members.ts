/**
 * 项目成员相关接口封装
 */
import api from './client'

export interface ProjectMember {
  user_id: number
  role: 'owner' | 'member' | 'viewer' | 'admin'
  joined_at?: string
  username?: string
  display_name?: string | null
}

/** 切换成员角色（member/viewer/admin，owner 或项目 admin） */
export function setMemberRole(projectId: number, userId: number, role: 'member' | 'viewer' | 'admin') {
  return api.patch<ProjectMember>(
    `/api/v1/projects/${projectId}/members/${userId}`,
    { role },
  )
}

/** 列出项目成员 */
export function listMembers(projectId: number) {
  return api.get<ProjectMember[]>(
    `/api/v1/projects/${projectId}/members`,
  )
}

/** 添加成员 */
export function addMember(projectId: number, username: string) {
  return api.post<ProjectMember>(
    `/api/v1/projects/${projectId}/members`,
    { username },
  )
}

/** 批量添加成员（一行一个用户名，也支持逗号分隔） */
export function batchAddMembers(projectId: number, usernames: string[]) {
  return api.post<{ added: string[]; failed: { username: string; message: string }[] }>(
    `/api/v1/projects/${projectId}/members/batch`,
    { usernames },
  )
}
/** 移除成员（传 user_id，后端路由为 /members/{user_id}） */
export function removeMember(projectId: number, userId: number) {
  return api.delete(
    `/api/v1/projects/${projectId}/members/${userId}`,
  )
}

/** 转让负责人（新负责人须已是成员；原负责人自动变为普通成员） */
export function transferOwner(projectId: number, userId: number) {
  return api.post<ProjectMember>(
    `/api/v1/projects/${projectId}/transfer`,
    { user_id: userId },
  )
}
