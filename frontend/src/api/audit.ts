// frontend/src/api/audit.ts
import api from './client'

export interface AuditLogEntry {
  id: number
  project_id: number | null
  user_id: number | null
  username: string
  action: 'create' | 'update' | 'delete'
  resource_type: 'project' | 'api' | 'example' | 'directory' | 'member'
  resource_id: number | null
  resource_name: string | null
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

