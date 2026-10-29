// 三级设置体系 API：系统配置 + 本项目配置（拍平：无引用行，统一列表以 origin 区分）
import api from './client'
import type { AIConfig, AIProbeMode, AIProtocol } from './bank'

export type { AIConfig }

export interface AIProvider {
  id: number
  name: string
  api_format: AIProtocol
  base_url: string
  model: string
  default_timeout_s: number
  /** token 预算**生效值**（没配 → 4000） */
  default_max_tokens?: number
  default_proxy_url?: string | null
  is_enabled: boolean
  sort_order: number
  remark?: string | null
  /** 服务端托管 Key 是否已配置（GET 永不返回 Key 本体） */
  has_hosted_key?: boolean
  /** 管理员标记：允许用户把它选为个人默认（全局助手等无项目动作） */
  allow_personal_use?: boolean
}

export interface AIProviderPayload {
  name: string
  api_format?: AIProtocol
  base_url: string
  model: string
  /** 写-only：新建即托管；编辑传空表示不轮换，后端永不回显 */
  api_key?: string
  default_timeout_s?: number
  /** token 预算基准；null/不传 = 后端默认 4000 */
  default_max_tokens?: number | null
  default_proxy_url?: string | null
  is_enabled?: boolean
  allow_personal_use?: boolean
  sort_order?: number
  remark?: string | null
}

export function listAIProviders() {
  return api.get<AIProvider[]>('/api/v1/ai-providers')
}
export function createAIProvider(payload: AIProviderPayload) {
  return api.post<AIProvider>('/api/v1/ai-providers', payload)
}
export function updateAIProvider(id: number, payload: Partial<AIProviderPayload>) {
  return api.put<AIProvider>(`/api/v1/ai-providers/${id}`, payload)
}
export function deleteAIProvider(id: number) {
  return api.delete<{ deleted: boolean; revoked_projects: number; cleared_defaults: number }>(
    `/api/v1/ai-providers/${id}`,
  )
}
export function testAIProvider(id: number, api_key?: string, model?: string) {
  return api.post<{ ok: boolean; detail: string; url: string; models: string[]; tried: string[] }>(
    `/api/v1/ai-providers/${id}/test`,
    { ...(api_key ? { api_key } : {}), ...(model ? { model } : {}) },
  )
}

export interface AIBindingPayload {
  name: string
  base_url?: string | null
  /** 写-only：新建本项目配置时必填（落库加密、永不回显）；编辑不传 */
  api_key?: string
  model?: string | null
  api_format?: AIProtocol
  probe_mode?: AIProbeMode
  timeout_s?: number | null
  /**
   * AI 生成的 token 预算（max_tokens 基准）。不传/null = 后端默认 4000。
   * 截断时后端按"在此基准上翻倍"逐级升档，所以不必一次设满。
   */
  max_tokens?: number | null
  proxy_url?: string | null
  priority?: number
  is_enabled?: boolean
  remark?: string | null
  thinking_meta?: Record<string, unknown> | null
  /** WP8：成本单价（美元 / 百万 token），不填=不计成本 */
  input_price_per_1m?: number | null
  output_price_per_1m?: number | null
}

export function listAIBindings(projectId: number) {
  return api.get<AIConfig[]>(`/api/v1/projects/${projectId}/ai-bindings`)
}
export function createAIBinding(projectId: number, payload: AIBindingPayload) {
  return api.post<AIConfig>(`/api/v1/projects/${projectId}/ai-bindings`, payload)
}
export function updateAIBinding(projectId: number, id: number, payload: Partial<AIBindingPayload>) {
  return api.put<AIConfig>(`/api/v1/projects/${projectId}/ai-bindings/${id}`, payload)
}
export function deleteAIBinding(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/ai-bindings/${id}`)
}
export function testAIBinding(projectId: number, id: number) {
  return api.post<{ ok: boolean; detail: string; url: string; models: string[]; tried: string[] }>(
    `/api/v1/projects/${projectId}/ai-bindings/${id}/test`,
  )
}

export interface DSPreset {
  id: number
  name: string
  db_type: 'mysql' | 'postgres' | 'sqlite' | 'redis'
  host: string
  port?: number | null
  database_name: string
  username: string
  is_enabled: boolean
  sort_order: number
  remark?: string | null
}

export interface DSPresetPayload {
  name: string
  db_type?: DSPreset['db_type']
  host?: string
  port?: number | null
  database_name?: string
  username?: string
  is_enabled?: boolean
  sort_order?: number
  remark?: string | null
}

export function listDSPresets() {
  return api.get<DSPreset[]>('/api/v1/datasource-presets')
}
export function createDSPreset(payload: DSPresetPayload) {
  return api.post<DSPreset>('/api/v1/datasource-presets', payload)
}
export function updateDSPreset(id: number, payload: Partial<DSPresetPayload>) {
  return api.put<DSPreset>(`/api/v1/datasource-presets/${id}`, payload)
}
export function deleteDSPreset(id: number) {
  return api.delete(`/api/v1/datasource-presets/${id}`)
}
export interface AIGrant {
  id: number
  provider_id: number
  project_id: number
  project_name?: string
  is_enabled: boolean
}
export interface DSGrant {
  id: number
  preset_id: number
  project_id: number
  project_name?: string
  is_enabled: boolean
}
export function listAIGrants(providerId: number) {
  return api.get<AIGrant[]>(`/api/v1/ai-providers/${providerId}/grants`)
}
export function grantAIProvider(providerId: number, projectIds: number[]) {
  return api.post<AIGrant[]>(`/api/v1/ai-providers/${providerId}/grants`, {
    project_ids: projectIds,
  })
}
export function revokeAIGrant(providerId: number, projectId: number) {
  return api.delete<{ revoked: boolean; revoked_projects: number; revoked_user_grants: number; cleared_defaults: number }>(
    `/api/v1/ai-providers/${providerId}/grants/${projectId}`,
  )
}
export function listGrantedAIProviders(projectId: number) {
  return api.get<AIProvider[]>(`/api/v1/projects/${projectId}/granted-ai-providers`)
}
export function listDSGrants(presetId: number) {
  return api.get<DSGrant[]>(`/api/v1/datasource-presets/${presetId}/grants`)
}
export function grantDSPreset(presetId: number, projectIds: number[]) {
  return api.post<DSGrant[]>(`/api/v1/datasource-presets/${presetId}/grants`, {
    project_ids: projectIds,
  })
}
export function revokeDSGrant(presetId: number, projectId: number) {
  return api.delete<{ revoked: boolean; affected_follow_rows: number }>(
    `/api/v1/datasource-presets/${presetId}/grants/${projectId}`,
  )
}
export function listGrantedDSPresets(projectId: number) {
  return api.get<DSPreset[]>(`/api/v1/projects/${projectId}/granted-datasource-presets`)
}

// ---- 用户级授权（托管 Key 配套：普通成员需授权行；owner/admin 短路免查） ----
export interface AIUserGrant {
  id: number
  provider_id: number
  project_id: number
  project_name?: string
  user_id: number
  username?: string
  granted_by: number
}
export function listAIUserGrants(providerId: number, projectId?: number) {
  return api.get<AIUserGrant[]>(`/api/v1/ai-providers/${providerId}/user-grants`, {
    params: projectId != null ? { project_id: projectId } : {},
  })
}
export function grantAIUsers(providerId: number, projectId: number, userIds: number[]) {
  return api.post<AIUserGrant[]>(`/api/v1/ai-providers/${providerId}/user-grants`, {
    project_id: projectId,
    user_ids: userIds,
  })
}
export function revokeAIUserGrant(providerId: number, grantId: number) {
  return api.delete<{ revoked: boolean }>(
    `/api/v1/ai-providers/${providerId}/user-grants/${grantId}`,
  )
}

export interface AIUsageSummary {
  days: number
  calls: number
  total_tokens: number
  cost_usd: number
  by_model: Array<{
    model: string
    calls: number
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
    cost_usd: number
  }>
}

export function getAIUsage(projectId: number, days = 30) {
  return api.get<AIUsageSummary>(`/api/v1/projects/${projectId}/ai/usage`, { params: { days } })
}

/* ---------- 个人可用配置（全局助手等「无项目」动作使用） ---------- */

export interface PersonalAIConfig {
  id: number
  name: string
  model: string
  /** 当前用户选中的个人默认；都没选时全为 false */
  is_default: boolean
}

/** 管理员标记了「允许个人使用」且启用的系统配置。 */
export function listMyAIConfigs() {
  return api.get<PersonalAIConfig[]>('/api/v1/users/me/ai-configs')
}

/** 传 null 表示交回「按优先级取第一份」。 */
export function setMyAIConfig(configId: number | null) {
  return api.put<void>('/api/v1/users/me/ai-config', { config_id: configId })
}
