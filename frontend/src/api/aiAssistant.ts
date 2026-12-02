/**
 * 全局 AI 助手 HTTP 客户端。
 *
 * 普通请求复用 `api/client.ts` 的 axios 实例（自动带 token 与 Accept-Language，
 * 错误统一弹 ElMessage）。流式问答必须走 `fetch`：axios 的浏览器适配器要等整个
 * 响应读完才 resolve，拿不到增量。
 *
 * 与后端的契约见 `backend/app/routers/ai_assistant.py`（P1 是伪流式：上游整段
 * 算完再按 80 字符分帧，所以「停止」只能中断前端渲染，取消不了模型调用）：
 *
 *   event: open  → data: {}
 *   event: delta → data: {"delta": "..."}
 *   event: done  → data: {conversation_id, answer, citations, navigate,
 *                         ai_config_id, model, error}
 */
import api, { loadStoredToken } from '@/api/client'
import { currentLocaleTag } from '@/locales'
import type { PreStep } from '@/utils/assistantActionRoute'
import type { PermissionAction } from '@/utils/assistantChatItem'
import { sweepUiStateForLogout } from '@/utils/logoutSweep'
import { createSseParser, type SseEvent } from '@/utils/sseFrames'

/**
 * 四个操作权限动作的唯一前端真源在 `utils/assistantChatItem.ts`（纯模块，
 * Node 守卫可直跑）。这里只转出给 API 消费者，避免第二份手写清单漂移。
 */
export { PERMISSION_ACTIONS } from '@/utils/assistantChatItem'
export type { PermissionAction } from '@/utils/assistantChatItem'

const BASE = '/api/v1/ai/assistant'

/* 托盘里一条显式添加的上下文素材。 */
export interface AssistantContextItem {
  /** 会话内唯一（c1,c2,… 递增），plan 响应用它回指条目。 */
  client_id: string
  kind: 'api' | 'page' | 'overlay'
  /** kind=api 时的接口 id（后端按 id+project_id 查库产 bundle）。 */
  id?: number
  /** kind=page/overlay 时的稳定 key（后端白名单校验）。 */
  key?: string
  /** 托盘展示名（前端拼装；后端 bundle 里的 name 才是真名）。 */
  label?: string
}

/**
 * 面板携带的上下文；`route` 恒有。顶层 page/overlay 已删，
 * 实体条目经 `items` 显式添加，切换页面不自动增删（A+B 素材模型）。
 */
export interface AssistantContext {
  route: string
  /** 显式添加的实体条目；默认空——切换页面不自动增删。 */
  items: AssistantContextItem[]
  project_id?: number | null
  api_id?: number | null
}

export interface AssistantConversation {
  id: number
  title: string
  updated_at: string
  selected_config_id?: number | null
}

/** 手册锚点，与 `ManualDrawer.slugify()` 同一口径。 */
export interface AssistantCitation {
  anchor: string
  title: string
  locale?: string
}

/** 后端 NAV_ROUTES 的别名已解析成前端真实路由名。 */
export interface AssistantNavigate {
  route: string
}

/* 用户消息附图（GET 消息列表返回）。 */
export interface AssistantMessageImage {
  id: number
  width: number | null
  height: number | null
  expired: boolean
}

export interface AssistantMessage {
  id: number
  role: string
  content: string
  /* 用户消息附带的图片；助手消息恒为空数组 */
  images?: AssistantMessageImage[]
  meta: {
    citations?: AssistantCitation[]
    navigate?: AssistantNavigate | null
    error?: string | null
    /** 生成降级说明（后端已本地化）：刷新历史后仍要能还原。 */
    notice?: string | null
    ai_config_id?: number | null
    model?: string | null
    /* V2 工作流消息的任务 id。 */
    workflow_task_id?: number | null
    /**
     * 任务 6：本轮因服务端权限关闭被拒的动作（固定顺序、已去重）。
     * 历史恢复要据此重新渲染「去开启」提示卡。
     */
    permission_denied?: PermissionAction[]
    /* 计划目标申报（徽标渲染数据，随消息持久化）。 */
    plan_targets?: Array<{ client_id: string, new?: boolean, example_id?: number }>
    plan_context_usage?: Array<{ client_id: string, role: 'target' | 'reference' | 'unused' }>
  } | null
  created_at: string
}

export interface AssistantConfig {
  configured: boolean
  name: string | null
  model: string | null
  source: string | null
  /** 会话 pin 存在但已不可用（停用/删除/授权撤销） */
  selected_config_invalid?: boolean
  /* 图片保留天数（发送提示用） */
  image_retention_days?: number
  /** 总开关：false 时前端隐藏图片入口，后端上传仍独立拒绝。 */
  image_enabled?: boolean
  /** 单条消息附图上限；与后端上传/绑定闸门同一个系统设置。 */
  image_per_message_max?: number
}

/**
 * 四项操作权限。
 *
 * 默认全关（fail closed）：服务端仍是最终强制层，前端开关只影响是否显示
 * 「去开启」入口，不参与服务端判定。
 */
export interface AIPermissions {
  allow_create: boolean
  allow_update: boolean
  allow_delete: boolean
  allow_datasource_query: boolean
}

/** `done` 帧的载荷；`error` 是错误码（ai_not_configured / llm_failed）而非文案。 */
export interface AssistantDone {
  conversation_id: number
  answer: string
  citations: AssistantCitation[]
  navigate: AssistantNavigate | null
  ai_config_id: number | null
  model: string | null
  error: string | null
  /**
   * 生成降级说明（后端已本地化、已脱敏）：生成类动作"已经调过模型但没成"
   * 时给的一句话，此时 answer 是手册兜底内容。与 error 分开——error 会让
   * 输入框把草稿退回（send() 返回 false），而这里答案已经送达。
   */
  notice?: string | null
  /* 计划目标申报（徽标渲染数据；空数组=无申报）。 */
  plan_targets?: Array<{ client_id: string, new?: boolean, example_id?: number }>
  plan_context_usage?: Array<{ client_id: string, role: 'target' | 'reference' | 'unused' }>
  /**
   * 本轮被服务端权限开关拒绝的动作（固定顺序、已去重）。
   * 非空时 answer 固定是人工步骤提示；前端渲染「去开启」提示卡。
   */
  permission_denied?: PermissionAction[]
  /** 写能力动作卡（后端确定性构造）；null = 本轮没有动作。 */
  action: ActionCardState | null
}

export interface AssistantStreamPayload {
  conversation_id: number | null
  message: string
  /** 缺省取当前界面语言；错误与确认卡的文案由后端按它本地化。 */
  locale?: string
  selected_config_id?: number | null
  context?: AssistantContext | Record<string, never>
  /* /10：显式目标门——plan.targets 恰一个条目时由 dock 回带（不猜）。 */
  target_client_id?: string
  target_example_id?: number
  /* 本次消息附带的 AI 图片 id（上传接口返回，尚未绑定）。 */
  image_ids?: number[]
  /**
   * 统一入口 /3：当前页面状态与生成补充说明。**请求级**数据：只发给
   * 本次配置的模型，不写入 context / 日志 / 消息 meta / 会话历史。
   * 后端按 parse_page_state 严格解析并截断，非法载荷失败关闭。
   */
  page_state?: Record<string, unknown> | null
  /** 生成补充说明（上限 4000 字符，由后端 truncate_generation_hint 兜底）。 */
  generation_hint?: string
  /** 用户点「停止」时中断读取（P1 只停渲染，上游调用已完成）。 */
  signal?: AbortSignal
}

export interface AssistantStreamHandlers {
  onDelta: (chunk: string) => void
  onDone: (done: AssistantDone) => void
  /**
   * `message` 是后端已本地化的文案；**空串**表示传输层失败（无响应体 / 网络
   * 中断 / 帧解析失败），调用方应回落到自己的通用文案，别把空串直接显示。
   */
  onError: (message: string) => void
}

export async function listAssistantConversations(query = ''): Promise<AssistantConversation[]> {
  const res = await api.get<AssistantConversation[]>(`${BASE}/conversations`, {
    params: { q: query.trim().slice(0, 120), limit: 100 },
  })
  return res.data
}

export async function createAssistantConversation(
  title?: string,
  selectedConfigId?: number | null,
): Promise<AssistantConversation> {
  const res = await api.post<AssistantConversation>(`${BASE}/conversations`, {
    title: title ?? null,
    // 仅在调用方显式提供时透传。创建接口对「省略」与「null」都落 NULL；
    // 真正区分 provided 的是 /v2/plan 与 /stream。
    ...(selectedConfigId !== undefined ? { selected_config_id: selectedConfigId } : {}),
  })
  return res.data
}

export async function deleteAssistantConversation(id: number): Promise<void> {
  await api.delete(`${BASE}/conversations/${id}`)
}

export async function renameAssistantConversation(id: number, title: string): Promise<AssistantConversation> {
  const res = await api.patch<AssistantConversation>(`${BASE}/conversations/${id}`, { title })
  return res.data
}

export async function setAssistantConversationModel(
  id: number,
  selectedConfigId: number | null,
): Promise<AssistantConversation> {
  const res = await api.put<AssistantConversation>(`${BASE}/conversations/${id}/model`, {
    selected_config_id: selectedConfigId,
  })
  return res.data
}

export async function fetchAssistantMessages(id: number): Promise<AssistantMessage[]> {
  const res = await api.get<AssistantMessage[]>(`${BASE}/conversations/${id}/messages`)
  return res.data
}

/**
 * 面板顶部的配置（能否发送、当前模型）。
 *
 * projectId 可选：带上时按项目作用域解析——C8 生成走项目级配置，只查
 * 服务端会把传入的 id 收敛成「用户真的看得见的项目」，不可见按无项目处理。
 */
export async function getAssistantConfig(
  projectId?: number,
  conversationId?: number,
): Promise<AssistantConfig> {
  const params: Record<string, number> = {}
  if (projectId != null) params.project_id = projectId
  // 与真实请求同口径：会话 pinned 的个人配置参与解析，否则面板会把
  // 「陈旧选择导致的未配置」显示成可发送。
  if (conversationId != null) params.conversation_id = conversationId
  const res = await api.get<AssistantConfig>(`${BASE}/config`, { params })
  return res.data
}

/** 读取当前用户的四项操作权限（服务端唯一真源）。 */
export async function getAIPermissions(): Promise<AIPermissions> {
  const res = await api.get<AIPermissions>(`${BASE}/permissions`)
  return res.data
}

/**
 * 保存四项操作权限。服务端返回落库后的完整快照；前端只认返回值，
 * 不在本地先改状态（失败时旧值不会被脏写入污染）。
 */
export async function putAIPermissions(flags: AIPermissions): Promise<AIPermissions> {
  const res = await api.put<AIPermissions>(`${BASE}/permissions`, flags)
  return res.data
}

// ---------------------------------------------------------------------------
// 写操作动作
//
// 契约（backend/app/routers/ai_assistant.py）：载荷由**服务端**构造——客户端
// 只传表单值 / 目标 ID / conversation_id，绝不传 project_id 给 apply（C4/C6）；
// C7 delete 的 project_id 是目标键的一部分（与 preview 同源）。
// 票据（confirm_token）由前端向 confirm_token.issue 的调用方（预留的签发
// 面板）取得——本层只负责携带。
// ---------------------------------------------------------------------------

/** 授权卡确认：签发本会话的代办授权（幂等）。 */
export async function grantAssistantAction(args: {
  conversation_id: number
  project_id: number | null
  capability: string
  action: string
}): Promise<{ granted: boolean }> {
  const res = await api.post(`${BASE}/actions/grant`, args)
  return res.data
}

/** C4 预览：未授权返回 requires_grant=true（不给摘要，授权卡在前）。 */
export async function previewTemplateApply(
  args: {
    example_id: number
    conversation_id: number
  } & TemplatePayload,
): Promise<TemplatePreview> {
  const res = await api.post(
    `${BASE}/actions/examples/${args.example_id}/preview`, args,
  )
  return res.data
}

/**
 * C4/C5 模板类载荷：响应正文与前置步骤**二选一**（服务端
 * `_template_payload_kind` 同口径，同时给/都不给都 400）。
 * 用联合类型而不是两个可选字段，让「两条都不给」在编译期就写不出来。
 */
export type TemplatePayload =
  | { response_body: string }
  | { pre_steps: PreStep[] }

/** C4/C5 apply：服务端构造载荷 + confirm_token。 */
export async function applyTemplateAction(
  args: {
    example_id: number
    conversation_id: number
    confirm_token: string
  } & TemplatePayload,
): Promise<ActionApplyResult> {
  const res = await api.post(
    `${BASE}/actions/examples/${args.example_id}/apply`, args,
  )
  return res.data
}

/** C6 预览：表单摘要（未授权 requires_grant）。 */
export async function previewProjectCreate(args: {
  conversation_id: number
  code: string
  name: string
  description?: string | null
}): Promise<ProjectPreview> {
  const res = await api.post(`${BASE}/actions/projects/preview`, args)
  return res.data
}

/** C6 apply。 */
export async function applyProjectAction(args: {
  conversation_id: number
  code: string
  name: string
  description?: string | null
  confirm_token: string
}): Promise<ActionApplyResult & { project_id: number | null }> {
  const res = await api.post(`${BASE}/actions/projects/apply`, args)
  return res.data
}

/** C7 影响范围预览（D10：清单 + 计数 + 可恢复性）。 */
export async function previewDeleteTargets(args: {
  conversation_id: number
  project_id: number
  target_type: string
  target_ids: number[]
}): Promise<DeleteImpact> {
  const res = await api.post(`${BASE}/actions/delete/preview`, args)
  return res.data
}

/** C7 apply：每次删除都要新票据（D8）。 */
export async function applyDeleteAction(args: {
  conversation_id: number
  project_id: number
  target_type: string
  target_ids: number[]
  names: string[] | null
  confirm_token: string
}): Promise<ActionApplyResult> {
  const res = await api.post(`${BASE}/actions/delete/apply`, args)
  return res.data
}

/**
 * C8 预览：算载荷摘要 + update 时的 before SQL；未授权返回 requires_grant。
 * `name`/`datasource_id` 在 update 时可省，声明了就必须与库中当前值一致。
 */
export async function previewSqlOperation(args: {
  conversation_id: number
  project_id: number
  sql_text: string
  name?: string | null
  datasource_id?: number | null
  bind_example_id?: number | null
  operation_id?: number | null
}): Promise<SqlPreview> {
  const res = await api.post(`${BASE}/actions/sql/preview`, args)
  return res.data
}

/** C8 apply：服务端重建载荷 + confirm_token。 */
export async function applySqlAction(args: {
  conversation_id: number
  project_id: number
  sql_text: string
  name?: string | null
  datasource_id?: number | null
  bind_example_id?: number | null
  operation_id?: number | null
  confirm_token: string
}): Promise<ActionApplyResult & { operation_id: number | null }> {
  const res = await api.post(`${BASE}/actions/sql/apply`, args)
  return res.data
}

/**
 * 签发确认票据：客户端只传载荷标识 + preview 给的摘要；服务端重构载荷
 * 比对后签发（摘要不一致拒签——票据只绑定服务端确认过的载荷）。
 */
export async function issueConfirmToken(args: {
  conversation_id: number
  kind: 'template' | 'project' | 'delete' | 'sql'
  example_id?: number
  response_body?: string
  /** C5：前置步骤载荷（与 response_body 二选一，服务端同口径校验）。 */
  pre_steps?: PreStep[]
  code?: string
  /** C8 update 时可为 null（= 不声明改名意图），后端 schema 同为 str | None。 */
  name?: string | null
  description?: string | null
  project_id?: number | null
  target_type?: string
  target_ids?: number[]
  names?: string[] | null
  /** C8：SQL 操作载荷（与 preview 完全同形，服务端据此重建摘要）。 */
  sql_text?: string
  datasource_id?: number | null
  bind_example_id?: number | null
  operation_id?: number | null
  payload_digest: string
}): Promise<{ token: string; expires_in: number }> {
  const res = await api.post(`${BASE}/actions/confirm-token`, args)
  return res.data
}

/** 一次性撤销（按 action 行的 capability 服务端分派）。 */
export async function undoAssistantAction(args: {
  action_id: number
  conversation_id: number
}): Promise<{ undone: boolean }> {
  const res = await api.post(`${BASE}/actions/${args.action_id}/undo`, {
    conversation_id: args.conversation_id,
  })
  return res.data
}

/** C4 预览响应：未授权只有 requires_grant。 */
export interface TemplatePreview {
  requires_grant: boolean
  payload_digest?: string
  target?: { example_id: number; name: string; project_id: number }
  before?: string | null
  after?: string | null
}

/** C6 预览响应。 */
export interface ProjectPreview {
  requires_grant: boolean
  payload_digest?: string
  form?: { code: string; name: string; description?: string | null }
}

/** C8 预览响应：creating=true → 新建；false → 改某条既有操作的 SQL。 */
export interface SqlPreview {
  requires_grant: boolean
  payload_digest?: string
  creating?: boolean
  /** 执行清单：全部来自服务端真值（客户端请求体不作数）。 */
  target?: {
    project_id: number
    operation_id: number | null
    bind_example_id: number | null
    name: string | null
    datasource_id: number | null
  }
  before?: string | null
  after?: string | null
}

/** C7 影响范围（与后端 deletion_impact_preview 同形）。 */
export interface DeleteImpact {
  /** 服务端构造的载荷摘要：签票时原样回传，服务端重构比对。 */
  payload_digest?: string
  targets: {
    id: number
    type: string
    name: string
    example_count?: number
    variable_count?: number
    api_count?: number
    /**
     * 以下计数与后端 deletion_impact_preview 同形（删项目/接口的级联删除面）。
     */
    operation_count?: number
    directory_count?: number
    asset_count?: number
    comment_count?: number
    member_count?: number
    token_count?: number
    conversation_count?: number
    datasource_count?: number
    upstream_snapshot_count?: number
    datasource_preset_grant_count?: number
    datasource_user_grant_count?: number
    ai_capability_grant_count?: number
    /** 删除数据银行操作（V2 删除步骤的 summary 与 C7 共用这套名词）：
     *  操作自身 + 绑定的 AI 会话链计数。 */
    bank_operation_count?: number
    ai_conversation_count?: number
    ai_message_count?: number
    ai_image_count?: number
    /** ai_action 不是删行：这些动作记录的 conversation_id 被置空。 */
    ai_action_count?: number
    /** 接口删除：示例历史版本数；项目删除：所有示例的历史版本数。 */
    version_count?: number
    example_version_count?: number
  }[]
  recoverable: boolean
}

/** apply 成功响应；action_id 是撤销按钮的凭据。 */
export interface ActionApplyResult {
  applied: boolean
  action_id: number
}

/**
 * 消息上挂的确认卡状态（store 层持有，ActionCard 按 kind 渲染）。
 * grant/diff/delete 三种待确认形态 + applied 收尾态。
 *
 * diff 卡被三条能力共用（C4 响应模板 / C5 前置步骤 / C8 SQL 操作），
 * 靠 `payload_kind` 区分载荷通道：确认执行时回到**各自**的 payload 字段，
 * 不能共用一条。
 */
export interface ActionCardState {
  kind: 'grant' | 'diff' | 'delete' | 'project' | 'applied'
  capability?: string
  /** diff 卡的载荷通道：默认按 response_body（C4）走。 */
  payload_kind?: 'response_body' | 'pre_steps' | 'sql'
  action?: string
  /** C4/C5：既是模板示例 id；C8：create 时的 bind_example_id。表单模式卡恒发 null。 */
  example_id?: number | null
  /** C8：非空 = update 该操作；null/undefined = create。 */
  operation_id?: number | null
  datasource_id?: number | null
  /** C8 生成说明与试运行结果（只读展示，不参与载荷）。 */
  explain?: string | null
  run_ok?: boolean | null
  /**
   * C5 确认清单的可读形态（顺序即执行顺序）。`after` 里只有裸 op_id，
   * 只给数字等于没披露——用户没法核对「7 是不是查订单」。
   */
  steps_detail?: { op_id: number; name: string; required: boolean }[]
  /** C8 目标披露：服务端查出的名称真值，让用户核对「挂到哪、用哪个库」。 */
  project_name?: string | null
  api_path?: string | null
  example_name?: string | null
  datasource_name?: string | null
  code?: string
  name?: string
  description?: string | null
  before?: string | null
  after?: string | null
  /* 选区外变更检测。unlocated=无法定位选区 */
  outside_changes?: Array<{ path?: string, before?: string, after?: string, unlocated?: boolean }>
  project_id?: number | null
  target_type?: string
  target_ids?: number[]
  names?: string[] | null
  targets?: DeleteImpact['targets']
  recoverable?: boolean
  action_id?: number
  /**
   * 卡片生成时 preview 服务端算出的摘要。
   *
   * 卡片」和「实际执行基线」脱钩：卡片展示后目标被改，点击时 preview 拿到
   * 的是新状态，旧卡片就被静默按新基线执行（C4/C5/C8 覆盖未展示的新版本，
   * C7 删掉卡片上未展示的新增子项）。摘要过期时服务端拒票，卡片重新
   * hydrate 后要求用户再看一眼。
   */
  payload_digest?: string
  /** 卡片正在向服务端核对执行清单（此时确认按钮必须禁用）。 */
  hydrating?: boolean
  /** 核对失败：没有可信基线，不能确认（只能取消后重来）。 */
  preview_failed?: boolean
  /**
   * 统一入口 /5：页面绑定卡字段。
   *
   * `apply_target` 决定写回通道：'example_editor' 走编辑器缓冲区，
   * 'bank_op' 走数据银行操作表单（表单模式不签 grant，故无 C8 确认按钮）；
   * 缺省 = 经典 C4/C5/C8 卡，保持原有服务端 apply 路径。
   * `page_token` 是同一实体多实例消歧与严格匹配判据，由 bridge 生成。
   */
  apply_target?: 'example_editor' | 'bank_op' | string | null
  page_token?: string | null
  /* C4 页面模式的诊断字段（服务端已按有界规则收敛）。 */
  api_id?: number | null
  render_ok?: boolean | null
  syntax_notes?: string[]
  sample_output?: string | null
  /**
   * 本卡片执行过 C8 create（apply 前 operation_id 为空）。
   *
   * apply 成功后 operation_id 会被服务端返回值回写，之后不能再拿
   * `operation_id == null` 判 create/update；undoAction 用这个标记决定
   * 撤销后是否广播页面刷新（create 要刷新，update 不动示例级 pre_steps）。
   */
  created_by_apply?: boolean
  /* C8 表单模式的试跑与变量推荐字段。 */
  sample_rows?: Record<string, unknown>[]
  row_count?: number
  capture_suggestions?: Array<{ var: string; path: string }>
  attempts?: number
}

/**
 * 处理一条完整事件。返回 `true` 表示应当中止读取（帧损坏，流已不可信）。
 *
 * 只认 `delta` / `done` 两种事件；`open` 与未来新增的事件名一律忽略，
 * 以便后端加帧时不至于让老前端报错。
 */
function handleEvent(ev: SseEvent, handlers: AssistantStreamHandlers): boolean {
  let data: unknown
  try {
    data = JSON.parse(ev.data)
  } catch {
    // 自家后端产出的帧解析不了，说明两端契约已经漂移：停下来报错，
    // 不要静默跳过 —— 跳过 `done` 帧会让气泡永远挂在 pending。
    handlers.onError('')
    return true
  }
  if (ev.event === 'delta') {
    const { delta } = data as { delta?: unknown }
    handlers.onDelta(typeof delta === 'string' ? delta : '')
  } else if (ev.event === 'done') {
    handlers.onDone(data as AssistantDone)
  }
  return false
}

/** 非 2xx 时尽量取出后端文案；取不到返回空串（422 的 detail 是数组，也走这里）。 */
async function readErrorMessage(res: Response): Promise<string> {
  try {
    const body: unknown = await res.json()
    if (typeof body === 'string') return body
    if (body && typeof body === 'object') {
      const { message, detail } = body as { message?: unknown; detail?: unknown }
      if (typeof message === 'string') return message
      if (typeof detail === 'string') return detail
    }
  } catch {
    /* 非 JSON 响应体 */
  }
  return ''
}

/**
 * /stream 请求体的唯一构造函数：抽出成纯函数是为了让
 * `page-state-contract` 守卫能**真跑构造结果** —— 断言 `page_state` /
 * `generation_hint` 只出现在顶层，`context` / `meta` 递归序列化后不含其值。
 * 全局约束：这两个字段是请求级数据，不进 AIMessage.context、不写日志、
 * 不写消息 meta、不进会话历史；只发给本次配置的模型。
 */
export function buildAssistantStreamBody(
  payload: AssistantStreamPayload,
  localeTag: string,
): Record<string, unknown> {
  return {
    conversation_id: payload.conversation_id,
    message: payload.message,
    locale: payload.locale ?? localeTag,
    context: payload.context ?? {},
    ...(payload.selected_config_id !== undefined
      ? { selected_config_id: payload.selected_config_id }
      : {}),
    ...(payload.target_client_id ? { target_client_id: payload.target_client_id } : {}),
    ...(payload.target_example_id ? { target_example_id: payload.target_example_id } : {}),
    ...(payload.image_ids?.length ? { image_ids: payload.image_ids } : {}),
    ...(payload.page_state !== undefined ? { page_state: payload.page_state } : {}),
    ...(payload.generation_hint !== undefined
      ? { generation_hint: payload.generation_hint }
      : {}),
  }
}

export async function streamAssistant(
  payload: AssistantStreamPayload,
  handlers: AssistantStreamHandlers,
): Promise<void> {
  const token = loadStoredToken()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
    'Accept-Language': currentLocaleTag(),
  }
  if (token) headers.Authorization = `Bearer ${token}`

  let res: Response
  try {
    res = await fetch(`${BASE}/stream`, {
      method: 'POST',
      headers,
      signal: payload.signal,
      // S4：请求体由 buildAssistantStreamBody 纯函数构造
      // 守卫能真跑构造结果，钉住「请求级字段只在顶层、context/meta 不携带」。
      body: JSON.stringify(buildAssistantStreamBody(payload, currentLocaleTag())),
    })
  } catch (err) {
    // 用户主动停止：不是错误，也别再动气泡
    if (payload.signal?.aborted) return
    if ((err as Error)?.name === 'AbortError') return
    handlers.onError('')
    return
  }

  if (!res.ok) {
    // 与 api/client.ts 响应拦截器的 401 分支同义：token 失效统一清掉并回登录页。
    // axios 的拦截器管不到 fetch，这里必须自己走一遍，否则面板会停在「发送失败」。
    if (res.status === 401) {
      // 同口径清 UI 状态键（不只 token），否则换号残留（见 utils/logoutSweep.ts）
      sweepUiStateForLogout()
      window.location.href = '/login?reason=expired'
      return
    }
    handlers.onError(await readErrorMessage(res))
    return
  }

  if (!res.body) {
    handlers.onError('')
    return
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const parser = createSseParser()
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      for (const ev of parser.push(decoder.decode(value, { stream: true }))) {
        if (handleEvent(ev, handlers)) {
          await reader.cancel().catch(() => {})
          return
        }
      }
    }
    // 冲掉解码器里残留的多字节字符，再吐没有结尾空行的末帧
    for (const ev of parser.push(decoder.decode())) {
      if (handleEvent(ev, handlers)) return
    }
    for (const ev of parser.flush()) {
      if (handleEvent(ev, handlers)) return
    }
  } catch (err) {
    if (payload.signal?.aborted || (err as Error)?.name === 'AbortError') return
    handlers.onError('')
  } finally {
    reader.releaseLock?.()
  }
}


// AI 图片 ----

export interface UploadedAssistantImage {
  id: number
  width: number
  height: number
  size_bytes: number
  thumb_size_bytes: number
}

/* 上传压缩后的图片。 */
export async function uploadAssistantImages(
  files: Blob[],
): Promise<UploadedAssistantImage[]> {
  const form = new FormData()
  files.forEach((blob, index) => {
    form.append('files', blob, `image-${index + 1}.webp`)
  })
  const res = await api.post<{ images: UploadedAssistantImage[] }>(
    '/api/v1/ai/images', form,
  )
  return res.data.images
}

/** 图片读取地址（需要 Bearer；展示层用 api 拉 blob 后转 objectURL）。 */
export function assistantImagePath(id: number, thumb = false): string {
  return `/api/v1/ai/images/${id}${thumb ? '/thumb' : ''}`
}
