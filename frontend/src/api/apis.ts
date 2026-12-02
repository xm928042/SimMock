/**
 * API（接口）相关请求。
 *
 * 一个 Project 下挂 N 个 Api，按 directory_id 归到目录；
 * directory_id=0 表示挂在根目录下。
 */
import api from './client'

export type MatchType = 'exact' | 'template' | 'contains' | 'regex'
export type HttpMethod =
  | 'GET'
  | 'POST'
  | 'PUT'
  | 'DELETE'
  | 'PATCH'
  | 'HEAD'
  | 'OPTIONS'

export interface ApiStep {
  op_id: number
  required?: boolean
  fallback?: Record<string, unknown> | null
  /** 本步超时（毫秒）：缺省 10000，后端区间 100~30000 */
  timeout_ms?: number
}

export interface ApiItem {
  id: number
  project_id: number
  directory_id: number
  method: HttpMethod
  path: string
  match_type: MatchType
  priority: number
  sort_order?: number
  name?: string | null
  description?: string | null
  // 接口级前后置（后端 0037+）：空=未配置（前置回落模板级，后置无回落），上限 10
  pre_steps?: ApiStep[] | null
  post_steps?: ApiStep[] | null
  created_at?: string
  updated_at?: string
}

/**
 * 列出某项目下的全部接口。
 *
 * 后端返回 PaginatedResponse：{items, total, page, page_size}。
 * 当前前端列表实际是通过 GET /projects/{id}/tree 渲染，所以这里只
 * 保留 wrapper 给未来用，类型也按后端真实结构声明。
 */
export interface ApiListResponse {
  items: ApiItem[]
  total: number
  page: number
  page_size: number
}
/**
 * 列出某项目下的接口。`pageSize` 默认走后端默认（20/页）。
 *
 * 需要**全量**时（例：数据银行「接口变量」Tab 的接口下拉，少一个接口就意味着
 * 那个接口下的变量在界面上永远看不见）显式传 `page_size` 上界 200。
 */
export function listApis(projectId: number, pageSize?: number) {
  return api.get<ApiListResponse>(`/api/v1/projects/${projectId}/apis`, {
    params: { page_size: pageSize },
  })
}

/**
 * 切到 contains/regex 前的覆盖预览（只返回真实相交的接口）。
 *
 * `truncated` 来自响应头 `X-Shadow-Truncated`：服务端按墙钟预算扫描（regex
 * 每条最坏 250ms），预算耗尽时只返回"已扫描部分"。**不把截断当完整清单**是
 * 这个接口的承重语义—— 调用方必须提示用户。
 */
export async function shadowPreview(
  projectId: number, method: string, excludeApiId?: number, path?: string, matchType?: string,
): Promise<{ data: ApiItem[]; truncated: boolean }> {
  const res = await api.get<ApiItem[]>(`/api/v1/projects/${projectId}/apis/shadow-preview`, {
    params: { method, exclude_api_id: excludeApiId, path: path ?? '', match_type: matchType ?? '' },
  })
  return { data: res.data, truncated: res.headers?.['x-shadow-truncated'] === 'true' }
}

import type { AxiosRequestConfig } from 'axios'

/* 接口下各模板近 7 天命中数。 */
export function getExampleHits(apiId: number, days = 7, config?: AxiosRequestConfig) {
  return api.get<Record<number, number>>(`/api/v1/apis/${apiId}/example-hits`, {
    ...config,
    params: { days },
  })
}

/**
 * 单个接口详情。
 *
 * options.silent=true 时不让 axios 拦截器弹默认错误提示，业务方自己处理。
 * 用于「这个接口可能刚好被删了」这类**预期内**的失败 —— 例如侧栏「工作台」
 * 会还原上次看的接口，而那个接口可能已被删除。此时要说的是
 * 「上次看的接口已不存在」而不是把接口层的原始报错直接抛给用户。
 */
export function getApi(apiId: number, options?: { silent?: boolean; signal?: AbortSignal }) {
  return api.get<ApiItem>(`/api/v1/apis/${apiId}`, {
    silent: options?.silent,
    signal: options?.signal,
  })
}

/** 新建接口。directory_id 不传走根目录。*/
export function createApi(
  projectId: number,
  payload: Partial<ApiItem> & Pick<ApiItem, 'method' | 'path'>,
) {
  return api.post<ApiItem>(`/api/v1/projects/${projectId}/apis`, payload)
}

/** 修改接口。*/
export function updateApi(apiId: number, payload: Partial<ApiItem>) {
  return api.put<ApiItem>(`/api/v1/apis/${apiId}`, payload)
}

/** 删除接口（连带 example）。*/
export function deleteApi(apiId: number) {
  return api.delete(`/api/v1/apis/${apiId}`)
}

/**
 * 克隆一个接口，连带其下所有 example。
 *
 * 后端会：
 * - 保持 path 与源完全相同；在名称末尾追加（副本）/（副本）-2/... 以区分
 * - 复制所有 example 字段
 * - 源的默认兜底在克隆里仍是默认（约束按 api_id 生效）
 */
export function cloneApi(apiId: number) {
  return api.post<ApiItem>(`/api/v1/apis/${apiId}/clone`)
}

/**
 * 批量移动接口到目标目录。用于树拖拽。
 *
 * options.silent=true 时不让 axios 拦截器弹默认错误提示，业务方自己处理。
 */
export function batchDelete(
  projectId: number,
  payload: { api_ids: number[]; directory_ids: number[] },
) {
  return api.post(`/api/v1/projects/${projectId}/batch-delete`, payload)
}

export function reorderTree(
  projectId: number,
  payload: { items: { type: string; id: number; sort_order: number; parent_id: number }[] },
) {
  return api.post(`/api/v1/projects/${projectId}/reorder`, payload)
}

export function batchMoveApis(
  projectId: number,
  payload: { api_ids: number[]; target_directory_id: number },
  options?: { silent?: boolean },
) {
  return api.post(
    `/api/v1/projects/${projectId}/apis/batch-move`,
    payload,
    { silent: options?.silent },
  )
}
