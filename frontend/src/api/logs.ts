/**
 * 调用日志接口。
 *
 * 日志记录每一次命中 Mock 引擎的请求与响应；测试工程师用它来排查
 * "为什么我的请求没拿到预期的返回"。
 */
import api from './client'

export interface LogBrief {
  id: number
  project_id: number
  api_id?: number | null
  example_id?: number | null
  request_method: string
  request_path: string
  response_status: number
  latency_ms: number
  matched_rule: string
  client_ip?: string | null
  created_at: string
}

export interface LogDetail extends LogBrief {
  request_headers?: Record<string, any> | null
  request_query?: Record<string, any> | null
  request_body?: string | null
  response_headers?: Record<string, any> | null
  response_body?: string | null
}

export interface LogStats {
  total: number
  earliest_at?: string | null
  latest_at?: string | null
  estimated_bytes: number
}

export interface LogFilter {
  method?: string
  status?: number
  path?: string
  matched_rule?: string
  since?: string
  until?: string
  page?: number
  page_size?: number
}

export interface PaginatedLogs {
  items: LogBrief[]
  total: number
  page: number
  page_size: number
}

export function listLogs(projectId: number, params?: LogFilter) {
  return api.get<PaginatedLogs>(
    `/api/v1/projects/${projectId}/logs`,
    { params },
  )
}

export function getLogDetail(logId: number) {
  return api.get<LogDetail>(`/api/v1/logs/${logId}`)
}

export function getLogStats(projectId: number) {
  return api.get<LogStats>(`/api/v1/projects/${projectId}/logs/stats`)
}

/** 手动清理日志，支持继承当前筛选条件。*/
export function clearLogs(projectId: number, params?: LogFilter) {
  return api.delete<{ deleted: number }>(
    `/api/v1/projects/${projectId}/logs`,
    { params },
  )
}
