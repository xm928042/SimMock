// 三级设置体系 API：系统预设 + 项目队列
import api from './client'
import type { AIConfig, AIProtocol } from './bank'

export type { AIConfig }

export interface AIProvider {
  id: number
  name: string
  api_format: AIProtocol
  base_url: string
  model: string
  default_timeout_s: number
  default_proxy_url?: string | null
  is_enabled: boolean
  sort_order: number
  remark?: string | null
}

export interface AIProviderPayload {
  name: string
  api_format?: AIProtocol
  base_url: string
  model: string
  default_timeout_s?: number
  default_proxy_url?: string | null
  is_enabled?: boolean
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
  return api.delete(`/api/v1/ai-providers/${id}`)
}
export function testAIProvider(id: number, api_key: string, model?: string) {
  return api.post<{ ok: boolean; detail: string; url: string; models: string[]; tried: string[] }>(
    `/api/v1/ai-providers/${id}/test`, { api_key, model },
  )
}

export interface AIBindingPayload {
  provider_id?: number | null
  name: string
  base_url?: string | null
  api_key: string
  model?: string | null
  timeout_s?: number | null
  proxy_url?: string | null
  priority?: number
  is_enabled?: boolean
  remark?: string | null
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
  return api.delete<{ revoked: boolean; affected_follow_rows: number }>(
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
