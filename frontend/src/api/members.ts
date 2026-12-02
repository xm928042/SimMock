/**
 * 项目成员相关接口封装
 */
import api from './client'
import type { UserBrief } from './auth'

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

/** 批量添加成员（一行一个用户名，也支持逗号分隔） */
export function batchAddMembers(projectId: number, usernames: string[]) {
  return api.post<{
    added: string[]
    // reason 是机器可读原因（not_found / owner / already_member），前端据此走 i18n；
    // message 是后端中文兜底，仅供日志/旧调用方，不要在模板里直出。
    failed: { username: string; message: string; reason?: string | null }[]
  }>(
    `/api/v1/projects/${projectId}/members/batch`,
    { usernames },
  )
}

/** 批量移除成员（前端从成员表格多选传 user_id） */
export function batchRemoveMembers(projectId: number, userIds: number[]) {
  return api.post<{ removed: number[]; failed: { user_id: number; message: string }[] }>(
    `/api/v1/projects/${projectId}/members/batch-remove`,
    { user_ids: userIds },
  )
}

/**
 * 添加成员弹窗的候选名单：后端已排除 owner 与现有成员。
 * total 大于 items.length 时说明命中超过单次上限，需要继续输入关键词收窄。
 */
export function listMemberCandidates(projectId: number, q = '', limit = 50) {
  return api.get<{ items: UserBrief[]; total: number; page: number; page_size: number }>(
    `/api/v1/projects/${projectId}/member-candidates`,
    { params: { q, limit } },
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
