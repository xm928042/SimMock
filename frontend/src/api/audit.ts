// frontend/src/api/audit.ts
import api from './client'

export interface AuditLogEntry {
  id: number
  project_id: number | null
  user_id: number | null
  username: string
  /** 操作者当前昵称；为空（用户已删除 / AI 操作者）时回退 username 显示 */
  display_name?: string | null
  action: 'create' | 'update' | 'delete'
  resource_type: 'project' | 'api' | 'example' | 'directory' | 'member'
  resource_id: number | null
  resource_name: string | null
  /** 由 AI 助手步骤触发时非空，用于操作人旁展示「AI 助手」标记 */
  ai_step_id?: number | null
  snapshot_before: Record<string, any> | null
  snapshot_after: Record<string, any> | null
  created_at: string
}

export interface AuditLogQuery {
  page?: number
  page_size?: number
  resource_type?: string
  action?: string
  user_id?: number
  project_id?: number
  since?: string
  until?: string
  keyword?: string
}

export interface PaginatedAuditLogs {
  items: AuditLogEntry[]
  total: number
  page: number
  page_size: number
}

export function fetchAuditLogs(
  projectId: number,
  params: AuditLogQuery = {},
) {
  return api.get<PaginatedAuditLogs>(
    `/api/v1/projects/${projectId}/audit-logs`,
    { params },
  )
}

export function fetchAllAuditLogs(params: AuditLogQuery = {}) {
  return api.get<PaginatedAuditLogs>(`/api/v1/audit-logs`, { params })
}

export function restoreAuditLog(auditId: number) {
  return api.post<AuditLogEntry>(`/api/v1/audit-logs/${auditId}/restore`)
}

/* 清理超期（仅 admin；delete 动作永久保留）。 */
export function cleanExpiredAudits(days = 180) {
  return api.post<{ deleted: number; retention_days: number }>(
    `/api/v1/audit-logs/clean-expired`,
    null,
    { params: { days } },
  )
}

/* 按筛选导出CSV（取证包）。 */
export function exportAuditLogs(params: AuditLogQuery = {}) {
  return api.get(`/api/v1/audit-logs/export`, {
    params,
    responseType: 'blob',
  })
}

