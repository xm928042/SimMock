/**
 * 日志详情「问 AI」的一次性槽位（`sessionStorage['simmock:ai-ask']`）。
 *
 * 历史：旧 AI 抽屉在 `watch(visible)` 里消费这个槽位；面板壳重构后消费链
 * 丢失（写入方还在、读方没有），表现为「提示已带入诊断上下文，打开助手
 * 输入框却是空的」。这里把「读 → 校验 → 拼草稿 → 删除」收敛成纯函数，
 * 组件只负责在打开时调用一次，守卫可脱离浏览器直接测行为。
 *
 * 槽位**只承载 question**：旧版 `LogDetailDrawer` 会把请求头/请求体/query/
 * 响应体拼进 `context`，新 bundle 若继续拼接，刷新后会把敏感原文重新送进
 * prompt。读到旧槽位的 `context` 一律忽略。
 *
 * 预算必须低于后端 `MESSAGE_LIMIT`（4000）：程序化赋值绕过输入框的
 * `maxlength`，追加后超限会先撞 422，日志问题根本发不出去。
 */
export const ASK_AI_STORAGE_KEY = 'simmock:ai-ask'
export const ASK_AI_DRAFT_LIMIT = 3900

export interface AskAiSlot {
  question: string
}

export interface AskAiStorage {
  getItem(key: string): string | null
  removeItem(key: string): void
}

function defaultStorage(): AskAiStorage | null {
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage
  } catch {
    return null
  }
}

function removeQuietly(storage: AskAiStorage | null): void {
  if (!storage) return
  try {
    storage.removeItem(ASK_AI_STORAGE_KEY)
  } catch {
    /* 隐私模式/被禁用：消费失败不影响本次草稿 */
  }
}

/** 只读解析；不删除。坏 JSON / 空问题一律返回 null。 */
export function readAskAiSlot(
  storage: AskAiStorage | null = defaultStorage(),
): AskAiSlot | null {
  if (!storage) return null
  let raw: string | null = null
  try {
    raw = storage.getItem(ASK_AI_STORAGE_KEY)
  } catch {
    return null
  }
  if (!raw) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return null
    const record = parsed as Record<string, unknown>
    const question = typeof record.question === 'string'
      ? record.question.trim()
      : ''
    if (!question) return null
    return { question }
  } catch {
    return null
  }
}

/** 读取并删除（一次性）；坏数据也删除，避免每次打开都重试同一份脏值。 */
export function consumeAskAiSlot(
  storage: AskAiStorage | null = defaultStorage(),
): AskAiSlot | null {
  const slot = readAskAiSlot(storage)
  removeQuietly(storage)
  return slot
}

/** 问题超预算时截断，绝不把内容原样塞进输入框。 */
export function buildAskAiDraft(
  slot: AskAiSlot,
  limit: number = ASK_AI_DRAFT_LIMIT,
): string {
  const question = (slot.question || '').trim()
  if (!question) return ''
  const budgetLimit = Math.max(1, Math.floor(limit))
  return question.slice(0, budgetLimit)
}

/**
 * 把转交问题合并进已有草稿：已有内容在前、转交问题在后，整体不超过预算。
 * 无已有草稿时等价于 buildAskAiDraft。
 */
export function mergeAskAiDraft(
  current: string,
  handoff: string,
  limit: number = ASK_AI_DRAFT_LIMIT,
): string {
  const existing = (current || '').trim()
  const incoming = (handoff || '').trim()
  const budgetLimit = Math.max(1, Math.floor(limit))
  if (!existing) return incoming.slice(0, budgetLimit)
  if (!incoming) return existing.slice(0, budgetLimit)
  const separator = '\n\n'
  const budget = budgetLimit - existing.length - separator.length
  if (budget <= 0) return existing.slice(0, budgetLimit)
  return `${existing}${separator}${incoming.slice(0, budget)}`
}

/** 面板打开时调用：返回可直接赋给输入框的草稿。 */
export function consumeAskAiDraft(
  storage: AskAiStorage | null = defaultStorage(),
): string | null {
  const slot = consumeAskAiSlot(storage)
  return slot ? buildAskAiDraft(slot) : null
}
