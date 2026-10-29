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
import { createSseParser, type SseEvent } from '@/utils/sseFrames'

const BASE = '/api/v1/ai/assistant'

/** 面板携带的页面上下文；`route` 恒有，id 类字段在对应页面之外为 null。 */
export interface AssistantContext {
  route: string
  project_id?: number | null
  api_id?: number | null
}

export interface AssistantConversation {
  id: number
  title: string
  updated_at: string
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

export interface AssistantMessage {
  id: number
  role: string
  content: string
  meta: {
    citations?: AssistantCitation[]
    navigate?: AssistantNavigate | null
    error?: string | null
    ai_config_id?: number | null
    model?: string | null
  } | null
  created_at: string
}

export interface AssistantConfig {
  configured: boolean
  name: string | null
  model: string | null
  source: string | null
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
}

export interface AssistantStreamPayload {
  conversation_id: number | null
  message: string
  /** 缺省取当前界面语言；错误与确认卡的文案由后端按它本地化。 */
  locale?: string
  context?: AssistantContext | Record<string, never>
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

export async function listAssistantConversations(): Promise<AssistantConversation[]> {
  const res = await api.get<AssistantConversation[]>(`${BASE}/conversations`)
  return res.data
}

export async function createAssistantConversation(
  title?: string,
): Promise<AssistantConversation> {
  const res = await api.post<AssistantConversation>(`${BASE}/conversations`, {
    title: title ?? null,
  })
  return res.data
}

export async function deleteAssistantConversation(id: number): Promise<void> {
  await api.delete(`${BASE}/conversations/${id}`)
}

export async function fetchAssistantMessages(id: number): Promise<AssistantMessage[]> {
  const res = await api.get<AssistantMessage[]>(`${BASE}/conversations/${id}/messages`)
  return res.data
}

export async function getAssistantConfig(): Promise<AssistantConfig> {
  const res = await api.get<AssistantConfig>(`${BASE}/config`)
  return res.data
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
      body: JSON.stringify({
        conversation_id: payload.conversation_id,
        message: payload.message,
        locale: payload.locale ?? currentLocaleTag(),
        context: payload.context ?? {},
      }),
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
      try {
        localStorage.removeItem('mockapi:token')
        sessionStorage.removeItem('mockapi:token')
      } catch {
        /* storage 不可用：下面照样跳登录页 */
      }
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
