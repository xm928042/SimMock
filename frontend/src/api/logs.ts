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

/**
 * 步骤执行明细的一行。
 *
 * ⚠️ 叶子字段的类型是「写侧形态的描述」，不是运行时保证：后端只清洗**外层**
 * 容器（顶层非对象 / 阶段非数组 / 元素非对象一律降级），单个 step 字典内部
 * 原样透传。所以脏库里 `{"ms": "12", "captured": [1,2]}` 会原封不动到这里，
 * 与下面的声明不符。**这些字段只供展示，不可编程访问**——调用方只能整段
 * `JSON.stringify` 交给 `BodyPreviewBox` 渲染，绝不能写 `entry.timeout_ms.toFixed()`
 * 这类假定类型的代码，否则脏数据会在界面上炸掉。
 *
 * 写入侧在 mock 引擎里就组装好（每步实际生效的 timeout_ms、掩码后的捕获值、
 * 截断 SQL、脱敏 URL），日志详情把它原样带出，界面只做展示、不做二次脱敏，
 * 也不尝试还原变量值——后端存的就已经是掩码。
 */
export interface LogStepDetail {
  /** 操作名 */
  op_name?: string
  /** 该步实际耗时（ms） */
  ms?: number
  /** ok / skipped / failed */
  status?: string
  /** 失败原因（仅非 ok 时有） */
  error?: string
  /** 本步捕获到的变量名 */
  captured_vars?: string[]
  /** 捕获值，已掩码（后端写入时 mask_step_value 处理过） */
  captured?: Record<string, string | null>
  /** 该步实际生效的超时毫秒数（不是操作自身的 timeout_ms） */
  timeout_ms?: number
  /**
   * 第 53 轮：本步有多少条捕获规则因**请求预算耗尽**被短路（值按未命中处理）。
   * 0 = 没发生短路。执行器明细为差值；解析失败/无权执行这类手工明细恒 0。
   */
  capture_skipped?: number
  /** db 步骤：SQL 前 500 字符 */
  sql_trunc?: string
  /** http 步骤：脱敏后的配置 URL */
  url?: string
}

/** 一行合记的前后置步骤明细；没配步骤时后端给 null。 */
export interface LogStepsDetail {
  pre?: LogStepDetail[]
  post?: LogStepDetail[]
}

/** 本次响应引用到的上游快照（0053）：只记引用关系，不存上游响应体。 */
export interface LogUpstreamRef {
  kind: 'api' | 'example'
  id: number
  snapshot_id?: number | null
  at?: string | null
}

export interface LogDetail extends LogBrief {
  request_headers?: Record<string, any> | null
  request_query?: Record<string, any> | null
  request_body?: string | null
  response_headers?: Record<string, any> | null
  response_body?: string | null
  /** 步骤明细只在详情给：列表每行挂一坨明细会放大整个列表 payload */
  steps_detail?: LogStepsDetail | null
  /** 上游响应引用（0053）：无引用时为 null/缺省 */
  upstream_refs?: LogUpstreamRef[] | null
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

export interface LogStatsSummary {
  total: number
  matched: number
  unmatched: number
  errors: number
  error_rate: number
  qps: number
  avg_ms?: number | null
  p50_ms?: number | null
  p95_ms?: number | null
  p99_ms?: number | null
}

export interface LogStatsPoint {
  bucket: string
  total: number
  errors: number
  unmatched: number
  avg_ms?: number | null
}

export interface LogStatusCount {
  status: number
  count: number
}

export interface LogUnmatchedPath {
  path: string
  count: number
}

export interface LogSlowApi {
  api_id: number
  api_name?: string | null
  method?: string | null
  path?: string | null
  count: number
  avg_ms?: number | null
  max_ms?: number | null
}

export interface LogNeverHitStub {
  id: number
  name: string
  api_id: number
  api_name?: string | null
  method?: string | null
  path?: string | null
}

export interface LogStatsResponse {
  since: string
  until: string
  bucket: 'hour' | 'day'
  summary: LogStatsSummary
  timeline: LogStatsPoint[]
  status_codes: LogStatusCount[]
  top_unmatched: LogUnmatchedPath[]
  top_slow: LogSlowApi[]
  never_hit_stubs: LogNeverHitStub[]
}

export function getLogStats(
  projectId: number,
  params: { since?: string; until?: string; bucket?: 'hour' | 'day' },
) {
  return api.get<LogStatsResponse>(
    `/api/v1/projects/${projectId}/logs/stats`,
    { params },
  )
}

/** WP7：把一条日志录成该接口的默认 Stub。 */
export function logToExample(projectId: number, logId: number) {
  return api.post(`/api/v1/projects/${projectId}/logs/${logId}/to-example`)
}
