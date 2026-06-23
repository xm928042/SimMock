/**
 * 项目成员相关接口封装
 */
import api from './client'

export interface ProjectMember {
  id: number
  project_id: number
  user_id: number
  role: 'owner' | 'member'
  joined_at?: string
  username?: string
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

/** 移除成员 */
export function removeMember(projectId: number, membershipId: number) {
  return api.delete(
    `/api/v1/projects/${projectId}/members/${membershipId}`,
  )
}
