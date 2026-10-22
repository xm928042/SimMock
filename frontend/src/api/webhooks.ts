/** 项目 Webhook（WP10）。 */
import api from './client'

export interface ProjectWebhook {
  id: number
  url: string
  events: string[]
  is_enabled: boolean
  has_secret: boolean
  created_at: string
}

export interface WebhookPayload {
  url: string
  secret?: string | null
  events: string[]
  is_enabled?: boolean
}

export const WEBHOOK_EVENTS = [
  { value: 'example.created', label: '模板创建' },
  { value: 'example.updated', label: '模板更新' },
  { value: 'example.deleted', label: '模板删除' },
  { value: 'example.rollback', label: '模板回滚' },
] as const

export function listWebhooks(projectId: number) {
  return api.get<ProjectWebhook[]>(`/api/v1/projects/${projectId}/webhooks`)
}
export function createWebhook(projectId: number, payload: WebhookPayload) {
  return api.post<ProjectWebhook>(`/api/v1/projects/${projectId}/webhooks`, payload)
}
export function updateWebhook(projectId: number, id: number, payload: Partial<WebhookPayload>) {
  return api.put<ProjectWebhook>(`/api/v1/projects/${projectId}/webhooks/${id}`, payload)
}
export function deleteWebhook(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/webhooks/${id}`)
}
