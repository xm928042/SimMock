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
  fetchAssistantMessages,
  getAssistantConfig,
  listAssistantConversations,
  streamAssistant,
  type AssistantCitation,
  type AssistantConfig,
  type AssistantContext,
  type AssistantConversation,
  type AssistantMessage,
  type AssistantNavigate,
} from '@/api/aiAssistant'
import { currentLocaleTag } from '@/locales'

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
  pending: boolean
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
    pending: false,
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

  async function refreshConversations(): Promise<void> {
    conversations.value = await listAssistantConversations()
  }

  async function ensureConfig(): Promise<void> {
    if (config.value === null) config.value = await getAssistantConfig()
  }

  /** 个人配置改过之后强制重取（面板头部的模型名不能停在旧值）。 */
  async function refreshConfig(): Promise<void> {
    config.value = await getAssistantConfig()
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
    context.value = next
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
  async function send(text: string): Promise<boolean> {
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
      pending: false,
    })
    // 必须是 reactive 对象：直接 push 裸对象后改局部变量不会触发更新
    const reply = reactive<ChatItem>({
      id: null,
      role: 'assistant',
      content: '',
      citations: [],
      navigate: null,
      error: null,
      pending: true,
    })
    messages.value.push(reply)

    let settled = false
    controller = new AbortController()
    try {
      await streamAssistant(
        {
          conversation_id: conversationId.value,
          message: content,
          locale: currentLocaleTag(),
          context: context.value ?? { route: '' },
          signal: controller.signal,
        },
        {
          onDelta: (chunk) => {
            reply.content += chunk
          },
          onDone: (done) => {
            settled = true
            // 用 done.answer 覆盖累积值：分帧只负责「看起来在打字」，最终以整段为准
            reply.content = done.answer
            reply.citations = done.citations ?? []
            reply.navigate = done.navigate
            reply.error = done.error
            const created = conversationId.value !== done.conversation_id
            conversationId.value = done.conversation_id
            if (created) void refreshConversations()
          },
          onError: (message) => {
            settled = true
            reply.error = message
          },
        },
      )
    } finally {
      const aborted = controller?.signal.aborted ?? false
      // 既没 done 也没 error 又没被用户停止：流提前断了，别让气泡永远 pending
      if (!settled && !aborted) reply.error = ''
      reply.pending = false
      controller = null
      sending.value = false
    }
    return reply.error === null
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
  }
})
