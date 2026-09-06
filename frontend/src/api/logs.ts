/**
 * 调用日志接口。
 *
 * 日志记录每一次命中 Mock 引擎的请求与响应；测试工程师用它来排查
 * "为什么我的请求没拿到预期的返回"。
 */
import api from './client'

export interface LogBrief {
  id: number
  project_id: number | null
 api_id?: number | null
 api_name?: string | null
example_id?: number | null
  example_name?: string | null
 request_method: string
  request_path: string
  response_status: number
  latency_ms: number
  delay_ms?: number | null
  total_ms?: number | null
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
  matched_count: number
  unmatched_count: number
  status_2xx: number
  status_4xx: number
  status_5xx: number
  avg_latency_ms: number
  top_slow: { path: string; latency_ms: number }[]
  top_miss: { path: string; count: number }[]
}

export interface LogFilter {
  method?: string
  status?: number
  path?: string
  matched_rule?: string
  api_id?: number
  api_name?: string
  example_id?: number
  unmatched_only?: boolean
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

/** REQ-023：按项目保留期清理过期日志（未设置保留期后端 400）。 */
export function cleanExpiredLogs(projectId: number) {
  return api.post<{ deleted: number }>(
    `/api/v1/projects/${projectId}/logs/clean-expired`,
  )
}
/** REQ-023：按当前筛选导出（CSV/JSON），浏览器直接下载。 */
export function exportLogs(
  projectId: number,
  params?: LogFilter,
  format: 'csv' | 'json' = 'csv',
) {
  const { page, page_size, ...filters } = params || {}
  return api.get(`/api/v1/projects/${projectId}/logs/export`, {
    params: { ...filters, format },
    responseType: 'blob',
  })
}

/**
 * 手动清理日志。
 *
 * - 只传 filter：按筛选条件删（沿用列表当前过滤）
 * - 只传 ids：按 id 删（前端勾选删除）
 * - 两者都不传：清空整个项目的日志（危险操作，前端会二次确认）
 */
export function clearLogs(
  projectId: number,
  params?: LogFilter,
  ids?: number[],
) {
  const query: Record<string, any> = { ...(params || {}) }
  if (ids && ids.length > 0) {
    // axios 默认对数组使用 `ids[]=1&ids[]=2`；后端 FastAPI Query(list[int]) 需要
    // `ids=1&ids=2`，用 paramsSerializer 显式重复 key
    return api.delete<{ deleted: number }>(
      `/api/v1/projects/${projectId}/logs`,
      {
        params: { ...query, ids },
        paramsSerializer: {
          indexes: null, // axios v1: 数组序列化为重复 key，不加下标
        },
      },
    )
  }
  return api.delete<{ deleted: number }>(
    `/api/v1/projects/${projectId}/logs`,
    { params: query },
  )
}
