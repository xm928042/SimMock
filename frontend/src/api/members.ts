/**
 * 项目成员相关接口封装
 */
import api from './client'

export interface ProjectMember {
  user_id: number
  role: 'owner' | 'member'
  joined_at?: string
  username?: string
  display_name?: string | null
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
