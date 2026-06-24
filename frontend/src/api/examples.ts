/**
 * ApiExample（响应样本）接口。
 *
 * 一个 Api 下挂多个 Example：
 * - is_default=true 的是兜底
 * - 其余 example 用 match_headers / match_query 做路由分流
 */
import api from './client'

export interface ApiExample {
  id: number
  api_id: number
  name: string
  match_headers?: Record<string, string> | null
  match_query?: Record<string, string> | null
  status_code: number
  response_headers?: Record<string, string> | null
  response_body?: string | null
  response_delay: number
  is_default: boolean
  created_at?: string
}

export function listExamples(apiId: number) {
  return api.get<ApiExample[]>(`/api/v1/apis/${apiId}/examples`)
}

export function createExample(
  apiId: number,
  payload: Partial<ApiExample>,
) {
  return api.post<ApiExample>(`/api/v1/apis/${apiId}/examples`, payload)
}

export function updateExample(
  exampleId: number,
  payload: Partial<ApiExample>,
) {
  return api.put<ApiExample>(`/api/v1/examples/${exampleId}`, payload)
}

export function deleteExample(exampleId: number) {
  return api.delete(`/api/v1/examples/${exampleId}`)
}

/**
 * 克隆一个 example。
 *
 * 后端会：
 * - 在同 API 下生成不冲突的 name（追加「（副本）」/「（副本）-2」/...）
 * - 复制所有字段
 * - is_default 强制 false，避免破坏「同 API 唯一默认」约束
 */
export function cloneExample(exampleId: number) {
  return api.post<ApiExample>(`/api/v1/examples/${exampleId}/clone`)
}
