import { ElMessage } from 'element-plus'
import api, { loadStoredToken } from '@/api/client'
import type { PermissionAction } from '@/api/aiAssistant'
import { currentLocaleTag } from '@/locales'
import { userFacingErrorText } from '@/utils/errorText'
import { sweepUiStateForLogout } from '@/utils/logoutSweep'
import { createSseParser } from '@/utils/sseFrames'

/** 后端 tool_forms.py 下发的字段元数据：表单字段清单的唯一真源。
 * Ruling 14：control 集合与 tool_forms.py 的 Control Literal 由跨端契约守卫对账。
 */
export interface V2FormField {
  name: string
  label_key: string
  control: 'text' | 'textarea' | 'number' | 'select' | 'switch' | 'code' | 'readonly_code'
  required: boolean
  /** 字符串选项（枚举）或 {value,label} 选项（如数据源：value 为数字 id）。 */
  options: Array<string | { value: string | number; label: string }>
  secret: boolean
  readonly: boolean
  value: unknown
  /** 引用字段（如 project_id）的人类可读标签，替代内部 id。 */
  display_value?: string
}
export interface V2TargetField {
  name: string
  label_key: string
  value: number | null
  /** 目标的可读名称：实体名称，或 $ref 目标的「步骤输出：<步骤标题>」标签。 */
  display_value?: string
}
export interface V2StepForm {
  tool: string
  fields: V2FormField[]
  /** 审批卡上突出显示的关键值（项目名/编码等）。 */
  key_values: Array<{ name: string; label_key: string; value: unknown }>
  /** 只读目标（接口/响应模板/操作/项目）：展示名称，缺名称时占位。 */
  targets?: V2TargetField[]
}
/**
 * 前后置步骤里对被删对象的引用位置：删除**不清理**这些 JSON，但依赖它的
 */
export interface V2StepReference {
  op_id: number
  api_id: number | null
  example_id: number | null
  phase: string
  /** 运行期口径：Api 级 pre_steps 非空时，模板级引用当前不执行。 */
  effective: boolean
  name: string
}
export interface V2StepImpact {
  target_type?: string
  target_ids?: number[]
  names?: string[]
  /** C7 重算的影响摘要：审批 digest 与执行前比对共用。 */
  impact_digest?: string
  /** 聚合计数（example_count/api_count/...），口径与 C7 target 相同。 */
  summary?: Record<string, number>
  /** 被影响的前/后置步骤引用（仅删除数据银行操作时非空）。 */
  references?: V2StepReference[]
  /** 目标已变化/不存在等稳定错误码；此时 impact_digest 缺省。 */
  error_code?: string
}
export interface V2Step {
  step_key: string
  tool_name: string
  status: string
  input: Record<string, unknown>
  depends_on: string[]
  output: Record<string, unknown> | null
  error_code: string | null
  /** 计划校验失败的可读原因（旧任务可能没有）。 */
  error_message?: string | null
  /** 稳定文案的英文半；英文界面优先用它，旧任务没有。 */
  error_message_en?: string | null
  approval_digest: string | null
  /** 删除步骤的影响范围；非删除步骤为 null。 */
  impact?: V2StepImpact | null
  /** 授权模式：per_action 的步骤没有会话级预授权，前端不得先调 grant。 */
  grant_mode?: string | null
  attempts: number
  /** 新增类步骤的可编辑业务表单；删除/笼统步骤没有。 */
  form?: V2StepForm | null
}
export interface V2Clarification {
  key: string
  prompt: string
  required: boolean
  reason?: string | null
  step_id?: string | null
  field_path?: string | null
  /** 控件形态由后端按工具输入模型推导；旧任务没有，按 text 渲染。 */
  control?: 'text' | 'select' | 'number' | 'switch'
  /** id 字段的候选资源；空数组表示无候选（降级为 number）。 */
  options?: { value: string | number; label: string }[]
  /** 候选被 MAX_OPTIONS 截断。 */
  options_truncated?: boolean
  /** 依赖是否已满足；false 时控件禁用并提示 blocked_by。 */
  ready?: boolean
  /** 未就绪时缺的前置字段 i18n key 列表（前端 t() 后展示）。 */
  blocked_by?: string[]
}
export interface V2ReplanError {
  code: string
  message_key: string
}
export interface V2OutlineStep {
  title: string
  description?: string
  tool_hint?: string
}
export interface V2OutlineCheckpoint {
  after_step_index?: number
  title: string
  instruction: string
  action_kind?: 'configure_datasource' | 'upload_asset' | 'external_setup' | 'manual_verify' | 'other'
  resume_goal?: string
  skippable?: boolean
}
export interface V2PlanOutline {
  goal: string
  summary: string
  can_auto_steps: V2OutlineStep[]
  manual_checkpoints: V2OutlineCheckpoint[]
  assumptions: string[]
  questions: string[]
  explicit_project_creation?: boolean
  target_project_id?: number | null
  domains?: string[]
  needs_confirmation?: boolean
  user_feedback_history?: string[]
}
export interface V2PlanProgressEvent {
  stage: string
  message: string
  attempt?: number | null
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
  /** 乐观并发令牌：步骤输入/新提案变更递增；回答提案时回传。 */
  revision?: number
  plan_version?: number
  /** 后端 state.py 矩阵下发的可用动作；按钮显隐以此为准。 */
  allowed_actions?: string[]
  /** 两段式编排待确认方案大纲（仅 awaiting_outline 下发）。 */
  outline?: V2PlanOutline | null
  /** 整份重排提案（确认前 live plan 不变）；无提案为 null。 */
  proposed_plan?: Record<string, unknown> | null
  /** 用户最近一次驳回说明；重排提案的「原因」就来自它。 */
  replan_feedback?: string | null
  /** 重排失败信号：仅 replanning 且有服务端失败记录时下发；无上游原文。 */
  replan_error?: V2ReplanError | null
}
const BASE = '/api/v1/ai/assistant/v2/tasks'

/**
 * 复杂 V2 编排/编译/重排/续编接口的请求超时（毫秒）。
 * 必须严格大于后端单次 LLM 调用最大超时（600s），避免前端先于服务端断开而吞掉真实报错。
 */
export const AI_TASK_TIMEOUT_MS = 660_000

/**
 * 会话内任务摘要列表（服务端最多 50 条，按 updated_at 倒序，不含 output）。
 * 摘要条的唯一事实源；详情仍由 getV2Task 按 taskId 拉取。
 */
export async function listV2Tasks(
  conversationId?: number | null,
  options?: { silent?: boolean },
): Promise<V2Task[]> {
  const { data } = await api.get<V2Task[]>(BASE, {
    params: conversationId == null ? undefined : { conversation_id: conversationId },
    // 轮询路径必须静默：3s 一次的全局面板 toast 会盖住摘要条/卡内行内态。
    silent: options?.silent,
  })
  return data
}

export async function getV2Task(id: number, options?: { silent?: boolean }): Promise<V2Task> {
  return (await api.get<V2Task>(`${BASE}/${id}`, { silent: options?.silent })).data
}
export async function cancelV2Task(id: number): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${id}/cancel`)).data
}
export async function approveV2Step(
  taskId: number, stepKey: string, digest: string,
  options?: { input?: Record<string, unknown>; revision?: number },
): Promise<V2Task> {
  // 有未保存的表单改动时随批准一起提交：服务端同一事务内落库再置 pending。
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/approve`,
    { digest, input: options?.input, revision: options?.revision },
  )).data
}

/** 保存某一步骤的业务字段（partial merge）；revision 不匹配时后端 400。 */
export async function patchV2StepInput(
  taskId: number, stepKey: string,
  input: Record<string, unknown>, revision: number,
): Promise<V2Task> {
  return (await api.patch<V2Task>(
    `${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/input`,
    { input, revision },
  )).data
}

/** 完整响应正文：任务载荷只带 2k 前缀，编辑长正文前必须拉全文。 */
export async function getV2StepBody(
  taskId: number, stepKey: string,
): Promise<{ body: string; truncated: boolean }> {
  return (await api.get(`${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/body`)).data
}

type V2PlanResult = Awaited<ReturnType<typeof planV2Task>>

export interface V2SseStreamOptions {
  onProgress?: (ev: V2PlanProgressEvent) => void
  signal?: AbortSignal
  silent?: boolean
}

async function postV2SseStream<T>(
  url: string,
  body: Record<string, unknown>,
  options: V2SseStreamOptions,
): Promise<T> {
  const token = loadStoredToken()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
    'Accept-Language': currentLocaleTag(),
  }
  if (token) headers.Authorization = `Bearer ${token}`
  const reportAndThrow = (err: unknown): never => {
    if (!options.silent) {
      ElMessage.error(userFacingErrorText(err))
    }
    throw err
  }
  let res: Response
  try {
    res = await fetch(url, {
      method: 'POST',
      headers,
      signal: options.signal,
      body: JSON.stringify(body),
    })
  } catch (rawErr) {
    if ((rawErr as { name?: string } | null)?.name === 'AbortError') {
      throw rawErr
    }
    const netErr = new Error('Network error') as Error & { code?: string }
    netErr.code = 'ERR_NETWORK'
    return reportAndThrow(netErr)
  }
  if (!res.ok) {
    if (res.status === 401) {
      sweepUiStateForLogout()
      window.location.href = '/login?reason=expired'
      throw new Error('Unauthorized')
    }
    let errData: unknown = null
    try {
      errData = await res.json()
    } catch { /* fallback below */ }
    const err = new Error(`HTTP ${res.status}`) as Error & {
      response?: { status: number; data?: unknown }
    }
    err.response = { status: res.status, data: errData }
    return reportAndThrow(err)
  }
  if (!res.body) {
    return reportAndThrow(new Error('Empty plan stream'))
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const parser = createSseParser()
  const state: {
    doneResult: T | null
    streamErr: {
      message?: string
      message_key?: string
      key?: string
      params?: Record<string, unknown>
      message_en?: string
      detail?: unknown
      code?: number | string
      status_code?: number
    } | null
  } = { doneResult: null, streamErr: null }
  const consume = (ev: { event: string; data: string }): boolean => {
    if (ev.event === 'progress') {
      try {
        const parsed = JSON.parse(ev.data) as V2PlanProgressEvent
        options.onProgress?.(parsed)
      } catch { /* ignore malformed progress */ }
      return false
    }
    if (ev.event === 'done') {
      state.doneResult = JSON.parse(ev.data) as T
      return true
    }
    if (ev.event === 'error') {
      try {
        state.streamErr = JSON.parse(ev.data) as typeof state.streamErr
      } catch {
        state.streamErr = { message: ev.data }
      }
      return true
    }
    return false
  }
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      for (const ev of parser.push(decoder.decode(value, { stream: true }))) {
        if (consume(ev)) {
          await reader.cancel().catch(() => {})
          break
        }
      }
      if (state.doneResult || state.streamErr) break
    }
    if (!state.doneResult && !state.streamErr) {
      for (const ev of parser.push(decoder.decode())) {
        if (consume(ev)) break
      }
      for (const ev of parser.flush()) {
        if (consume(ev)) break
      }
    }
  } catch (readErr) {
    if ((readErr as { name?: string } | null)?.name === 'AbortError') {
      throw readErr
    }
    return reportAndThrow(readErr)
  } finally {
    reader.releaseLock?.()
  }
  if (state.streamErr) {
    const errInfo = state.streamErr
    const status = typeof errInfo.status_code === 'number'
      ? errInfo.status_code
      : (errInfo.code === 401 ? 401 : 400)
    if (status === 401) {
      sweepUiStateForLogout()
      window.location.href = '/login?reason=expired'
      throw new Error('Unauthorized')
    }
    const err = new Error(errInfo.message || 'Planning failed') as Error & {
      response?: { status: number; data?: Record<string, unknown> }
    }
    err.response = {
      status,
      data: {
        message: errInfo.message,
        message_key: errInfo.message_key ?? errInfo.key,
        params: errInfo.params,
        message_en: errInfo.message_en,
        detail: errInfo.detail,
      },
    }
    return reportAndThrow(err)
  }
  if (!state.doneResult) {
    return reportAndThrow(new Error('Plan stream ended without result'))
  }
  return state.doneResult
}

async function planV2TaskStream(
  args: Record<string, unknown>,
  options: V2SseStreamOptions,
): Promise<V2PlanResult> {
  return postV2SseStream<V2PlanResult>(
    '/api/v1/ai/assistant/v2/plan/stream',
    { ...args, orchestrate: true },
    options,
  )
}

export async function planV2Task(args: {
  message: string
  project_id?: number | null
  conversation_id?: number | null
  context?: Record<string, unknown>
  locale?: string
  selected_config_id?: number | null
  /* 本次消息附带的 AI 图片 id */
  image_ids?: number[]
  /**
   * 统一入口 当前页面状态。只参与 /v2/plan 确定性意图预路由，
   * 不随用户消息落库、不进会话历史（后端 V2PlanRequest 同口径）。
   */
  page_state?: Record<string, unknown> | null
}, options?: {
  onProgress?: (ev: V2PlanProgressEvent) => void
  signal?: AbortSignal
}): Promise<{
    task: V2Task | null
    conversation_id: number
    plan: Record<string, unknown>
    issues: Array<Record<string, unknown>>
    /* /10：模型申报的缺失实体（kind/name/client_id），0 步计划展示用 */
    context_missing?: Array<{ kind: string, name?: string, client_id?: string }>
    /** 生成预路由命中：{capability, page_kind}；其余能力为 null。 */
    generation?: { capability: string; page_kind?: string | null } | null
    /**
     * /6：服务端权限裁剪出的缺失动作（固定顺序、已去重）。
     * 非空且 task=null 时前端保留本地用户气泡并渲染提示卡，不转 /stream。
     */
    permission_denied?: PermissionAction[]
    /**
     * 权限拒绝正文（人工步骤 + 授权提示）。全裁剪时等于落库正文；
     * 混合计划时是 summary 之后追加的那段；无拒绝时为 null。
     */
    permission_message?: string | null
    /**
     * 明确拒绝类请求的固定边界文案。服务端已把用户消息与该回答落库；
     * 非空时前端直接收敛本地气泡，不再转 /stream（否则会再等一次回答）。
     */
    boundary?: string | null
    /* Router 硬门：answer/generate/execute/write；旧后端可为空。 */
    kind?: 'answer' | 'generate' | 'execute' | 'write' | null
    /** 分类依据（如 write_verb:新建 / write_intent_ambiguous），观测与回归统计用。 */
    intent_reason?: string | null
  }> {
  if (options?.onProgress) {
    return planV2TaskStream(args as Record<string, unknown>, options)
  }
  return (await api.post(`/api/v1/ai/assistant/v2/plan`, args, {
    timeout: AI_TASK_TIMEOUT_MS,
    signal: options?.signal,
  })).data
}

/** Stage 2：确认方案大纲并编译具体步骤（If-Match revision）。 */
export async function confirmV2Outline(
  taskId: number,
  payload: { revision: number; feedback?: string; selected_config_id?: number | null; locale?: string },
  options?: V2SseStreamOptions,
): Promise<V2Task> {
  if (options?.onProgress) {
    return postV2SseStream<V2Task>(
      `${BASE}/${taskId}/outline/confirm/stream`,
      payload as Record<string, unknown>,
      options,
    )
  }
  return (await api.post<V2Task>(`${BASE}/${taskId}/outline/confirm`, payload, {
    timeout: AI_TASK_TIMEOUT_MS,
    signal: options?.signal,
    silent: options?.silent,
  })).data
}

/** Stage 2：基于用户意见调整待确认方案大纲。 */
export async function reviseV2Outline(
  taskId: number,
  payload: { revision: number; feedback: string; selected_config_id?: number | null; locale?: string },
  options?: V2SseStreamOptions,
): Promise<V2Task> {
  if (options?.onProgress) {
    return postV2SseStream<V2Task>(
      `${BASE}/${taskId}/outline/revise/stream`,
      payload as Record<string, unknown>,
      options,
    )
  }
  return (await api.post<V2Task>(`${BASE}/${taskId}/outline/revise`, payload, {
    timeout: AI_TASK_TIMEOUT_MS,
    signal: options?.signal,
    silent: options?.silent,
  })).data
}

/** Stage 4：人工接力检查点完成后继续（触发动态续编，If-Match revision）。 */
export async function continueV2Checkpoint(
  taskId: number,
  stepKey: string,
  payload: { revision: number; note?: string; selected_config_id?: number | null; locale?: string },
): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/checkpoints/${encodeURIComponent(stepKey)}/continue`,
    payload,
    { timeout: AI_TASK_TIMEOUT_MS },
  )).data
}

/** Stage 4：跳过可跳过的人工接力检查点并继续后续非依赖步骤（If-Match revision）。 */
export async function skipV2Checkpoint(
  taskId: number,
  stepKey: string,
  payload: { revision: number; selected_config_id?: number | null; locale?: string },
): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/checkpoints/${encodeURIComponent(stepKey)}/skip`,
    payload,
    { timeout: AI_TASK_TIMEOUT_MS },
  )).data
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

/** 驳回一步：立即返回 replanning，AI 评估由 runV2Replan 轮询推进。 */
export async function rejectV2Step(
  taskId: number, stepKey: string, feedback: string,
): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/steps/${encodeURIComponent(stepKey)}/reject`,
    { feedback },
  )).data
}

/** 驱动一次重排评估（服务端租约防重入；客户端每 3s 调一次直到离开 replanning）。 */
export async function runV2Replan(
  taskId: number,
  options?: { silent?: boolean },
): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/replan/run`,
    undefined,
    { silent: options?.silent, timeout: AI_TASK_TIMEOUT_MS },
  )).data
}

export async function confirmV2Replan(taskId: number, revision: number): Promise<V2Task> {
  return (await api.post<V2Task>(
    `${BASE}/${taskId}/replan/confirm`, { revision },
  )).data
}

/* 放弃提案，回到未被修改的原计划。 */
export async function rejectV2Replan(taskId: number): Promise<V2Task> {
  return (await api.post<V2Task>(`${BASE}/${taskId}/replan/reject`)).data
}

export async function updateV2TaskPlan(
  taskId: number,
  plan: Record<string, unknown>,
  // If-Match：必须传打开编辑器时的 revision；后端的整份替换会拒绝陈旧快照。
  revision: number,
): Promise<V2Task> {
  return (await api.put<V2Task>(`${BASE}/${taskId}/plan`, { plan, revision })).data
}

export async function answerV2Clarifications(
  taskId: number,
  answers: Record<string, unknown>,
  revision?: number,
): Promise<V2Task> {
  // 重排提案回答必须带 If-Match；初始澄清也带上，服务端可选校验。
  const body: Record<string, unknown> = { answers }
  if (revision !== undefined) body.revision = revision
  return (await api.post<V2Task>(`${BASE}/${taskId}/clarifications`, body)).data
}
