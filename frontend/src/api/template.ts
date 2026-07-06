/**
 * 模板调试相关接口。
 *
 * 这些接口给"模板编辑器 + 函数库 + 用户手册"几个面板用，
 * 不直接对接 Mock 引擎本身——Mock 引擎的渲染发生在 mock 入口路由。
 */
import type { AxiosRequestConfig } from 'axios'
import api from './client'

export interface RequestCtx {
  method?: string
  path?: string
  headers?: Record<string, any>
  query?: Record<string, any>
  body?: string | null
  path_params?: Record<string, any>
  client_ip?: string | null
}

export interface PreviewResult {
  ok: boolean
  mode: 'json' | 'text' | string
  output?: string | null
  error?: { code: string; message: string; path?: string | null } | null
}

export interface ValidateIssue {
  level: 'error' | 'warning'
  code: string
  message: string
  path?: string | null
  // 1-based 行 / 列 / 区间，给编辑器 setMarkers 用
  line?: number | null
  column?: number | null
  end_line?: number | null
  end_column?: number | null
}

export interface ValidateResult {
  ok: boolean
  mode: string
  issues: ValidateIssue[]
}

export interface TryResult {
  ok: boolean
  value?: any
  type?: string | null
  error?: { code: string; message: string; path?: string | null } | null
}

export interface FunctionMeta {
  name: string
  category: string
  signature: string
  description: string
  example: string
  returns: string
}

export interface FunctionsResp {
  categories: { key: string; label: string }[]
  functions: FunctionMeta[]
}

export function previewTemplate(
  payload: { template: string; mode?: 'auto' | 'json' | 'text'; request?: RequestCtx },
  config?: AxiosRequestConfig,
) {
  return api.post<PreviewResult>('/api/v1/template/preview', payload, config)
}

export function validateTemplate(
  payload: { template: string; mode?: 'auto' | 'json' | 'text' },
  config?: AxiosRequestConfig,
) {
  return api.post<ValidateResult>('/api/v1/template/validate', payload, config)
}

export function tryExpression(payload: {
  expression: string
  request?: RequestCtx
}) {
  return api.post<TryResult>('/api/v1/template/try', payload)
}

export function listFunctions(category?: string) {
  return api.get<FunctionsResp>('/api/v1/template/functions', {
    params: category ? { category } : undefined,
  })
}

export function getManual() {
  return api.get<{ format: string; content: string }>(
    '/api/v1/template/manual',
  )
}
