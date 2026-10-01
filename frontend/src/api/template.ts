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

/**
 * 一条快照在预览里的身份与新鲜度（后端 capture_cache 产出）。
 *
 * `stale=true` = 配置指纹对不上，这份值是**改之前**的配置跑出来的。
 * 这不是可选装饰：不标就等于让用户相信一条**测过但没测当前这一条**的
 * 规则（本项目在 BankOpDialog.applyPreview 上已经吃过一次这种亏）。
 */
export interface PreviewSnapshotOp {
  operation_id: number
  op_name: string
  /** epoch 秒（后端存 BIGINT，避��� datetime 双库方言差异） */
  captured_at: number
  vars: string[]
  stale: boolean
}

export interface PreviewSnapshot {
  used: boolean
  /** 任一命中的操作配置已改 → 整体标「配置已改」 */
  stale: boolean
  ops: PreviewSnapshotOp[]
}

export interface PreviewResult {
  ok: boolean
  mode: 'json' | 'text' | string
  output?: string | null
  error?: { code: string; message: string; path?: string | null } | null
  /** 传了 project_id 才有；渲染失败时也会回传（用户同样要知道值有多旧） */
  snapshot?: PreviewSnapshot | null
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
  payload: {
    template: string
    mode?: 'auto' | 'json' | 'text'
    request?: RequestCtx
    /**
     * 项目 id。**只用来读「上次快照」**（前置步骤捕获值的结构），
     * 让预览能渲染出 `${vars.bank.*}` 而不必每次点「试一试」。
     * 缺省 = 不读快照，行为与 2026-10-02 之前逐字一致。
     */
    project_id?: number | null
  },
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
