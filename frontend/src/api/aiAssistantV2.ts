import api from '@/api/client'

export interface V2Step {
  step_key: string
  tool_name: string
  status: string
  input: Record<string, unknown>
  depends_on: string[]
  output: Record<string, unknown> | null
  error_code: string | null
  approval_digest: string | null
  attempts: number
}
export interface V2Clarification {
  key: string
  prompt: string
  required: boolean
  reason?: string | null
  step_id?: string | null
  field_path?: string | null
}
export interface V2Task {
  id: number
  request_text: string
  plan: Record<string, unknown>
  goal: string
  summary: string
  status: string
  project_id: number | null
  created_at: string
  updated_at: string
  steps: V2Step[]
  clarifications: V2Clarification[]
}
const BASE = '/api/v1/ai/assistant/v2/tasks'

export async function listV2Tasks(conversationId?: number | null): Promise<V2Task[]> {
  return (await api.get<V2Task[]>(BASE, {
    params: conversationId != null ? { conversation_id: conversationId } : {},
  })).data
}
export async function getV2Task(id: number): Promise<V2Task> {
  return (await api.get<V2Task>(`${BASE}/${id}`)).data
}
export async function cancelV2Task(id: number): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${id}/cancel`)).data
}
export async function approveV2Step(taskId: number, stepKey: string, digest: string): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/approve`, { digest },
  )).data
}

export async function planV2Task(args: {
  message: string
  project_id?: number | null
  conversation_id?: number | null
  context?: Record<string, unknown>
  locale?: string
  selected_config_id?: number | null
}): Promise<{ task: V2Task; conversation_id: number; plan: Record<string, unknown>; issues: Array<Record<string, unknown>> }> {
  return (await api.post(`/api/v1/ai/assistant/v2/plan`, args)).data
}
export async function grantV2Step(taskId: number, stepKey: string): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/grant`,
  )).data
}
export async function runV2TaskStep(taskId: number): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${taskId}/run`)).data
}

export async function pauseV2Task(id: number): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${id}/pause`)).data
}
export async function resumeV2Task(id: number): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${id}/resume`)).data
}
export async function retryV2Step(taskId: number, stepKey: string): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/retry`)).data
}

export async function updateV2TaskPlan(taskId: number, plan: Record<string, unknown>): Promise<V2Task> {
  return (await api.put<V2Task>(`${BASE}/${taskId}/plan`, { plan })).data
}

export async function answerV2Clarifications(
  taskId: number,
  answers: Record<string, unknown>,
): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${taskId}/clarifications`, { answers })).data
}
