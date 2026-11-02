/**
 * 全局 AI 助手面板的状态。
 *
 * 设计口径（spec D2/M8）：会话跟着人走，全局一条 —— 面板在任何页面打开都
 * 接着上次的对话，只有用户主动「新开会话」才断开。上下文（当前页面 / 项目 /
 * 接口）随每次发送带走，不随会话保存。
 *
 * 这里只存**原始**结果（内容、锚点、路由名、错误码），不存任何文案：
 * 展示层按当前界面语言取 i18n 键，切换语言时已渲染的消息也跟着换。
 */
import { defineStore } from 'pinia'
import { reactive, ref } from 'vue'

import {
  applyDeleteAction,
  applyProjectAction,
  applySqlAction,
  applyTemplateAction,
  fetchAssistantMessages,
  getAssistantConfig,
  grantAssistantAction,
  issueConfirmToken,
  listAssistantConversations,
  previewDeleteTargets,
  previewProjectCreate,
  previewSqlOperation,
  previewTemplateApply,
  streamAssistant,
  undoAssistantAction,
  type ActionCardState,
  type AssistantCitation,
  type AssistantConfig,
  type AssistantContext,
  type AssistantConversation,
  type AssistantMessage,
  type AssistantNavigate,
  type TemplatePayload,
} from '@/api/aiAssistant'
import { currentLocaleTag } from '@/locales'
import { buildSqlCardRequest, parsePreSteps, routeDiffCard } from '@/utils/assistantActionRoute'
import { emitAssistantApplied } from '@/utils/assistantApplied'

/** 面板里的一条消息；本地乐观插入的用户消息还没有服务端 id。 */
export interface ChatItem {
  id: number | null
  role: 'user' | 'assistant'
  content: string
  citations: AssistantCitation[]
  navigate: AssistantNavigate | null
  /**
   * `null` = 无错误；
   * `''`   = 失败但后端没给文案（网络中断 / 帧损坏），展示层回落通用文案；
   * 其它   = 错误码（ai_not_configured / llm_failed）或后端已本地化的文案。
   */
  error: string | null
  /** 生成降级说明（后端已本地化）：与 error 分开，不触发草稿回填。 */
  notice: string | null
  pending: boolean
  /** 非空 = 这条消息上挂着确认卡（授权/diff/删除影响），渲染层按 kind 出卡。 */
  action: ActionCardState | null
}

function toChatItem(m: AssistantMessage): ChatItem {
  const meta = m.meta ?? {}
  return {
    id: m.id,
    role: m.role === 'assistant' ? 'assistant' : 'user',
    content: m.content,
    citations: meta.citations ?? [],
    navigate: meta.navigate ?? null,
    error: meta.error ?? null,
    notice: typeof meta.notice === 'string' ? meta.notice : null,
    pending: false,
    action: null,
  }
}

export const useAssistantStore = defineStore('assistant', () => {
  const open = ref(false)
  const context = ref<AssistantContext | null>(null)
  const conversationId = ref<number | null>(null)
  const messages = ref<ChatItem[]>([])
  const conversations = ref<AssistantConversation[]>([])
  const config = ref<AssistantConfig | null>(null)
  const sending = ref(false)

  /** 首次打开面板时拉配置 + 历史，只做一次；失败则下次打开重试。 */
  let bootstrapped = false
  let controller: AbortController | null = null

  async function refreshConversations(query = ''): Promise<void> {
    conversations.value = await listAssistantConversations(query)
  }

  async function ensureConfig(): Promise<void> {
    if (config.value === null) {
      config.value = await getAssistantConfig(context.value?.project_id ?? undefined)
    }
  }

  /** 个人配置改过之后强制重取（面板头部的模型名不能停在旧值）。 */
  async function refreshConfig(): Promise<void> {
    config.value = await getAssistantConfig(context.value?.project_id ?? undefined)
  }

  async function loadConversation(id: number): Promise<void> {
    conversationId.value = id
    messages.value = (await fetchAssistantMessages(id)).map(toChatItem)
  }

  async function bootstrap(): Promise<void> {
    if (bootstrapped) return
    bootstrapped = true
    try {
      await Promise.all([ensureConfig(), refreshConversations()])
      // 会话跟着人走：默认接着最近一条，而不是每次开面板都空窗
      const latest = conversations.value[0]
      if (latest && conversationId.value === null) await loadConversation(latest.id)
    } catch {
      // 面板照常打开；单条请求的错误已由 axios 拦截器提示过
      bootstrapped = false
    }
  }

  /** 打开面板；传入上下文时覆盖上一次的（每个页面打开都带最新的）。 */
  async function openAssistant(next?: AssistantContext): Promise<void> {
    open.value = true
    if (next) context.value = next
    await bootstrap()
  }

  function closeAssistant(): void {
    open.value = false
  }

  /**
   * 页面切换后更新上下文，但**不**清空会话（D2 会话跟着人走）。
   * 面板全局唯一，只在打开时取一次上下文会让后续提问还打在上一页的项目上。
   */
  function updateContext(next: AssistantContext): void {
    const prevProject = context.value?.project_id ?? null
    context.value = next
    // 项目变了 → 生效配置可能不同（项目级 AI 配置）。不重取的话面板会拿
    // 上一个项目（或全局）的可用性判断能不能发送（审计 I-6）。失败不阻塞。
    if ((next.project_id ?? null) !== prevProject && config.value !== null) {
      void refreshConfig().catch(() => { /* 配置拉取失败：保持旧值，发送时自有报错 */ })
    }
  }

  /** 用户主动断开：清空当前会话，下一次发送由后端新建（标题取首条消息）。 */
  function newChat(): void {
    if (sending.value) stop()
    conversationId.value = null
    messages.value = []
  }

  async function selectConversation(id: number): Promise<void> {
    if (sending.value) stop()
    await loadConversation(id)
  }

  /** 停止本次回答：P1 只中断前端渲染（后端整段算完才分帧）。 */
  function stop(): void {
    controller?.abort()
    sending.value = false
  }

  /**
   * 发送一条消息，返回**是否真的拿到了回答**。
   *
   * 返回值给面板用：没发出去时它要把正文还回输入框，否则用户刚粘进来的
   * 一大段就随着一次网络抖动没了。
   */
  async function send(text: string, selectedConfigId?: number | null): Promise<boolean> {
    const content = text.trim()
    if (!content || sending.value) return false

    sending.value = true
    messages.value.push({
      id: null,
      role: 'user',
      content,
      citations: [],
      navigate: null,
      error: null,
      notice: null,
      pending: false,
      action: null,
    })
    // 必须是 reactive 对象：直接 push 裸对象后改局部变量不会触发更新
    const reply = reactive<ChatItem>({
      id: null,
      role: 'assistant',
      content: '',
      citations: [],
      navigate: null,
      error: null,
      notice: null,
      pending: true,
      action: null,
    })
    messages.value.push(reply)

    let settled = false
    // 每轮发送持有自己的 controller。stop() 允许用户立刻开始下一轮，
    // 因此旧请求的回调/finally 绝不能读取或清理全局 controller（它可能已
    // 指向新请求），也不能在 abort 后继续污染会话状态。
    const requestController = new AbortController()
    controller = requestController
    try {
      await streamAssistant(
        {
          conversation_id: conversationId.value,
          message: content,
          locale: currentLocaleTag(),
          context: context.value ?? { route: '' },
          ...(selectedConfigId !== undefined ? { selected_config_id: selectedConfigId } : {}),
          signal: requestController.signal,
        },
        {
          onDelta: (chunk) => {
            if (requestController.signal.aborted) return
            reply.content += chunk
          },
          onDone: (done) => {
            if (requestController.signal.aborted) return
            settled = true
            // 用 done.answer 覆盖累积值：分帧只负责「看起来在打字」，最终以整段为准
            reply.content = done.answer
            reply.citations = done.citations ?? []
            reply.navigate = done.navigate
            reply.error = done.error
            reply.notice = done.notice ?? null
            // 写能力动作卡（后端确定性构造）挂到本条回复上——消息正文里的
            // JSON 不当指令（Task 7 brief 第 1 条），卡片是唯一动作来源。
            // C7 delete 卡：后端 targets（{id,type,name}[]）→ 前端 apply 流程
            // 需要 target_ids（preview/apply/签票都用它），这里同源派生。
            if (done.action) {
              const a = done.action as ActionCardState
              if (a.kind === 'delete' && a.targets?.length) {
                a.target_type = a.target_type ?? a.targets[0]?.type
                a.target_ids = a.targets.map((t) => t.id)
              }
              reply.action = a
            }
            const created = conversationId.value !== done.conversation_id
            conversationId.value = done.conversation_id
            // 卡片一出现就 preview 一次，把「用户看到的清单」与「签票用的
            // 摘要」绑在同一份服务端状态上（P0：点击时重算会让旧卡片
            // 按新基线静默执行）。异步进行，确认时会等它完成。
            if (reply.action) {
              void hydrateActionCard(reply.action, done.conversation_id)
            }
            if (created) void refreshConversations()
          },
          onError: (message) => {
            if (requestController.signal.aborted) return
            settled = true
            reply.error = message
          },
        },
      )
    } catch {
      // fetch/SSE 传输异常也必须收敛成失败结果：否则 submit() 的 await 会抛出，
      // 已清空的输入草稿无法按 boolean=false 路径恢复。
      if (!requestController.signal.aborted) {
        settled = true
        reply.error = ''
      }
    } finally {
      const aborted = requestController.signal.aborted
      // 旧请求只收尾自己的气泡；只有仍是当前请求时才能释放全局发送状态。
      if (!settled && !aborted) reply.error = ''
      reply.pending = false
      if (controller === requestController) {
        controller = null
        sending.value = false
      }
    }
    return !requestController.signal.aborted && reply.error === null
  }

  /**
   * 挂确认卡到某条消息（或最后一条助手消息）。卡片是渲染层的唯一动作
   * 来源——消息文本里即使出现 JSON，也不当指令执行（Task 7 brief 第 1 条）。
   */
  function attachAction(action: ActionCardState | null, msgIndex?: number): void {
    const idx = msgIndex ?? messages.value.length - 1
    const item = messages.value[idx]
    if (item) item.action = action
  }

  /** 授权卡「同意」：签发本会话授权；成功返回 true（上层据此继续流程）。 */
  async function grantAction(card: ActionCardState): Promise<boolean> {
    if (conversationId.value === null) return false
    try {
      await grantAssistantAction({
        conversation_id: conversationId.value,
        project_id: card.project_id ?? null,
        capability: card.capability ?? '',
        action: card.action ?? 'update',
      })
      return true
    } catch {
      return false
    }
  }

  /** preview 的 before 可能是字符串（模板/SQL）或数组（C5 前置步骤）。 */
  function beforeText(value: unknown): string | null | undefined {
    if (typeof value === 'string' || value == null) {
      return value as string | null | undefined
    }
    try {
      return JSON.stringify(value, null, 2)
    } catch {
      return undefined
    }
  }

  /** 卡片载荷（C4 响应正文 / C5 前置步骤）， hydrate 与 apply 共用一份。 */
  function templatePayloadOf(card: ActionCardState): TemplatePayload | null {
    if (card.payload_kind === 'pre_steps') {
      const steps = parsePreSteps(card.after)
      return steps === null ? null : { pre_steps: steps }
    }
    return { response_body: card.after ?? '' }
  }

  /**
   * 同一张卡的 preview 只跑一次：卡片出现时发起，用户点确认时 await。
   * WeakMap 不参与序列化，也不影响卡片渲染。
   */
  const hydrating = new WeakMap<ActionCardState, Promise<boolean>>()

  /**
   * 卡片 → 服务端 preview：把摘要与「执行清单」写回卡片本身。
   *
   * P0（第四轮审计）：此前 preview 是在点击确认时现调的，卡片展示后目标被
   * 别人改动时，点击会拿**新状态**的摘要签票——票据校验只管「本次点击内
   * 三端一致」，于是一张旧卡被静默按新基线执行（C4/C5/C8 覆盖未展示的新
   * 版本，C7 删掉卡片上没展示的新增子项）。现在浏览器只认卡片上的 digest；
   * 服务端发现状态已变 → 拒票，卡片重新 hydrate，用户必须再看一眼。
   *
   * C7 的 targets 计数也来自这里（runner 的删除卡只带 id/type/name，
   * 不带计数——不补这一步，影响范围永远是空的）。
   */
  async function runHydrate(card: ActionCardState, cid: number): Promise<boolean> {
    try {
      if (card.kind === 'delete') {
        if (!card.target_type || !card.target_ids?.length) return false
        const prev = await previewDeleteTargets({
          conversation_id: cid,
          project_id: card.project_id ?? 0,
          target_type: card.target_type,
          target_ids: card.target_ids,
        })
        if (conversationId.value !== cid) return false
        card.targets = prev.targets
        card.recoverable = prev.recoverable
        card.payload_digest = prev.payload_digest
        return Boolean(prev.payload_digest)
      }
      if (card.kind === 'project') {
        if (!card.code) return false
        const prev = await previewProjectCreate({
          conversation_id: cid,
          code: card.code,
          name: card.name ?? '',
          description: card.description ?? null,
        })
        if (conversationId.value !== cid || prev.requires_grant) return false
        card.payload_digest = prev.payload_digest
        return Boolean(prev.payload_digest)
      }
      if (card.kind !== 'diff') return false
      const channel = routeDiffCard(card)
      if (channel === 'sql') {
        const base = buildSqlCardRequest(card, cid)
        if (base === null) return false
        const prev = await previewSqlOperation(base)
        if (conversationId.value !== cid || prev.requires_grant) return false
        // 服务端真值的 before 回填；after 保持模型原文——它是用户确认的
        // 载荷，不能被展示层顺手改写（改了就与票据摘要不是同一份）。
        card.before = beforeText(prev.before) ?? card.before
        card.payload_digest = prev.payload_digest
        return Boolean(prev.payload_digest)
      }
      if (channel !== 'template' || !card.example_id) return false
      const payload = templatePayloadOf(card)
      if (payload === null) return false
      const prev = await previewTemplateApply({
        example_id: card.example_id,
        conversation_id: cid,
        ...payload,
      })
      if (conversationId.value !== cid || prev.requires_grant) return false
      card.before = beforeText(prev.before) ?? card.before
      card.example_name = prev.target?.name ?? card.example_name
      card.payload_digest = prev.payload_digest
      return Boolean(prev.payload_digest)
    } catch {
      return false
    }
  }

  /** 确保卡片已绑定 preview 摘要；已在跑就复用同一份。 */
  function hydrateActionCard(
    card: ActionCardState,
    cid: number | null = conversationId.value,
  ): Promise<boolean> {
    if (card.payload_digest) {
      card.hydrating = false
      card.preview_failed = false
      return Promise.resolve(true)
    }
    if (cid === null) return Promise.resolve(false)
    const running = hydrating.get(card)
    if (running) return running
    card.hydrating = true
    card.preview_failed = false
    const pending = runHydrate(card, cid)
      .then((ok) => {
        // 失败 ≠ 可以退化成「点击时再 preview」：没有可信基线就保持禁用，
        // 由用户取消后重来（第五轮审计 P0 残留）。
        card.preview_failed = !ok
        return ok
      })
      .finally(() => {
        card.hydrating = false
        hydrating.delete(card)
      })
    hydrating.set(card, pending)
    return pending
  }

  /**
   * 确认失败后清摘要并重新预览：卡片展示的是当前状态，下次点击按新基线签票。
   * 重新预览完成前 payload_digest 为空，确认按钮保持禁用——用户必须再看一眼。
   */
  function refreshAfterFailure(card: ActionCardState, cid: number): void {
    card.payload_digest = undefined
    void hydrateActionCard(card, cid)
  }

  /**
   * diff 卡「确认执行」（C4/C5）：卡片摘要 → 票据 → apply。
   * 任何一步失败都把卡片留在原地（票据/授权没消费掉之前用户可重试），
   * 错误文案写回卡片所在消息。
   */
  async function applyTemplateCard(card: ActionCardState): Promise<'applied' | 'expired' | 'failed'> {
    const cid = conversationId.value
    if (cid === null || !card.example_id) return 'failed'
    // 载荷通道跟着卡片走：C5 的 after 是 pre_steps 的 JSON 文本，按 C4 的
    // response_body 发出去等于把一份 JSON 数组写进响应模板（审计 I-3 同源
    // 的错配，只是换了方向）。解析不出合法步骤就失败，不部分采纳。
    const payload = templatePayloadOf(card)
    if (payload === null) return 'failed'
    // 没有卡片出现时核对的摘要 = 用户没看过执行清单：拒绝执行，绝不在
    // 点击时补一次 preview（那正是旧 P0 的静默换基线）。
    if (!card.payload_digest) return 'failed'
    try {
      const tokenRes = await issueConfirmToken({
        conversation_id: cid,
        kind: 'template',
        example_id: card.example_id,
        ...payload,
        payload_digest: card.payload_digest,
      })
      const res = await applyTemplateAction({
        example_id: card.example_id,
        conversation_id: cid,
        ...payload,
        confirm_token: tokenRes.token,
      })
      card.kind = 'applied'
      card.action_id = res.action_id
      emitAssistantApplied({
        capability: String(card.capability ?? 'response_template'),
        project_id: card.project_id ?? null,
        example_id: card.example_id ?? null,
      })
      return 'applied'
    } catch {
      refreshAfterFailure(card, cid)
      return 'failed'
    }
  }

  /**
   * C8 diff 卡「确认执行」：卡片摘要 → 票据（kind='sql'）→ apply。
   *
   * 卡片上的 after 是模型生成的 SQL，但载荷三处（preview/签票/apply）用
   * **同一组入参**由服务端重建，摘要对不上就拒签——卡片只负责展示与
   * 发起，不承担「载荷真相」。前置条件不满足（缺项目/SQL/名称）直接失败。
   */
  async function applySqlCard(card: ActionCardState): Promise<'applied' | 'expired' | 'failed'> {
    const cid = conversationId.value
    const base = buildSqlCardRequest(card, cid)
    if (base === null) return 'failed'
    // 同上：摘要只能来自卡片出现时的 preview，点击时补算等于换基线。
    if (!card.payload_digest) return 'failed'
    try {
      const tokenRes = await issueConfirmToken({
        ...base,
        kind: 'sql',
        payload_digest: card.payload_digest,
      })
      const res = await applySqlAction({ ...base, confirm_token: tokenRes.token })
      card.kind = 'applied'
      card.action_id = res.action_id
      // C8 新建操作会把它挂成目标示例的 pre_steps：当前页持有的 example
      // 数据（试运行风险项、变量补全名单）需要刷新。注意编辑器「Pre-steps」
      // 页签编辑的是**接口级**步骤，不渲染示例级 pre_steps（2026-11-01 实测）。
      // update（operation_id 非空）不碰示例级 pre_steps：广播会让当前页
      // 误报「AI 已更新该模板」并做一次无意义重拉。
      if (card.operation_id == null) {
        emitAssistantApplied({
          capability: String(card.capability ?? 'sql'),
          project_id: card.project_id ?? null,
          example_id: card.example_id ?? null,
        })
      }
      return 'applied'
    } catch {
      refreshAfterFailure(card, cid!)
      return 'failed'
    }
  }

  /** C6 确认卡「确认」：卡片摘要 → 票据 → apply。 */
  async function applyProjectCard(card: ActionCardState): Promise<'applied' | 'expired' | 'failed'> {
    const cid = conversationId.value
    if (cid === null || !card.code) return 'failed'
    if (!card.payload_digest) return 'failed'
    try {
      const tokenRes = await issueConfirmToken({
        conversation_id: cid,
        kind: 'project',
        code: card.code,
        name: card.name ?? '',
        description: card.description ?? null,
        payload_digest: card.payload_digest,
      })
      const res = await applyProjectAction({
        conversation_id: cid,
        code: card.code, name: card.name ?? '',
        description: card.description ?? null,
        confirm_token: tokenRes.token,
      })
      card.kind = 'applied'
      card.action_id = res.action_id
      // C6 成功后必须能跳到新项目（spec §9.4 第 5 步）；project_id 由 apply 返回。
      card.project_id = res.project_id
      return 'applied'
    } catch {
      refreshAfterFailure(card, cid)
      return 'failed'
    }
  }

  /** C7 删除卡「确认」：卡片影响范围+摘要 → 票据 → apply。 */
  async function applyDeleteCard(card: ActionCardState): Promise<'applied' | 'expired' | 'failed'> {
    const cid = conversationId.value
    if (cid === null || !card.target_type || !card.target_ids) return 'failed'
    // 删除的影响清单必须已经展示（targets 回填 + 摘要同时来自 preview）。
    if (!card.payload_digest) return 'failed'
    try {
      const tokenRes = await issueConfirmToken({
        conversation_id: cid,
        kind: 'delete',
        project_id: card.project_id ?? 0,
        target_type: card.target_type,
        target_ids: card.target_ids,
        payload_digest: card.payload_digest,
      })
      const res = await applyDeleteAction({
        conversation_id: cid,
        project_id: card.project_id ?? 0,
        target_type: card.target_type,
        target_ids: card.target_ids,
        // names 服务端重查（I-5：三端同源，客户端值不参与）——传 null 占位
        names: null,
        confirm_token: tokenRes.token,
      })
      card.kind = 'applied'
      card.action_id = res.action_id
      return 'applied'
    } catch {
      refreshAfterFailure(card, cid)
      return 'failed'
    }
  }

  /** 一次性撤销（applied 卡上的撤销按钮）。 */
  async function undoAction(card: ActionCardState): Promise<boolean> {
    if (conversationId.value === null || !card.action_id) return false
    try {
      await undoAssistantAction({
        action_id: card.action_id,
        conversation_id: conversationId.value,
      })
      // 撤销同样改了目标（模板正文 / 前置步骤 / 数据银行操作）：页面要跟着刷新。
      // 例外：C8 update 的撤销只回写操作本身，不动示例级 pre_steps。
      const sqlUpdateUndo =
        String(card.capability ?? '') === 'sql' && card.operation_id != null
      if (!sqlUpdateUndo) {
        emitAssistantApplied({
          capability: String(card.capability ?? ''),
          project_id: card.project_id ?? null,
          example_id: card.example_id ?? null,
        })
      }
      return true
    } catch {
      return false
    }
  }

  return {
    open,
    context,
    conversationId,
    messages,
    conversations,
    config,
    sending,
    openAssistant,
    closeAssistant,
    updateContext,
    newChat,
    selectConversation,
    refreshConversations,
    refreshConfig,
    stop,
    send,
    attachAction,
    hydrateActionCard,
    grantAction,
    applyTemplateCard,
    applySqlCard,
    applyProjectCard,
    applyDeleteCard,
    undoAction,
  }
})
