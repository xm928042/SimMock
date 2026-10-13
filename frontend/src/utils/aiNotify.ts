/**
 * AI 生成任务的跨组件通知状态（2026-08-31）。
 *
 * AiAssistDrawer 内部持有一份权威运行副本；本模块读写**同一份 localStorage**
 * （键与结构与 drawer 完全一致），让抽屉外的组件（如工具栏「AI 助手」按钮）
 * 也能感知任务完成/未读，实现呼吸提醒。
 */
import { getAIConversationMessages, listAIConversations } from '@/api/bank'
// 相对路径 + 显式 .ts：保持被 node 测试直接 import 时可解析（值导入必须有扩展名）
import { parseUtc } from './datetime.ts'

const TASK_KEY = 'mockapi:ai-tasks'
const UNREAD_KEY = 'mockapi:ai-unread'
const TASK_TTL_MS = 30 * 60 * 1000

export interface AiTask {
  key: string
  projectId: number
  conversationId: number // 0 = 新会话（结果会话 ID 由后端生成）
  assistantCount: number
  startedAt: number
  title: string
}

function readAllTasks(): Record<string, AiTask[]> {
  try {
    return JSON.parse(localStorage.getItem(TASK_KEY) || '{}')
  } catch {
    return {}
  }
}

export function readTasks(projectId: number): AiTask[] {
  const now = Date.now()
  return (readAllTasks()[String(projectId)] || []).filter(
    (t) => now - t.startedAt <= TASK_TTL_MS,
  )
}

export function writeTasks(projectId: number, tasks: AiTask[]) {
  const all = readAllTasks()
  const others = Object.fromEntries(
    Object.entries(all).filter(([pid]) => Number(pid) !== projectId),
  )
  localStorage.setItem(TASK_KEY, JSON.stringify({ ...others, [String(projectId)]: tasks }))
}

export function removeTask(projectId: number, key: string) {
  writeTasks(projectId, readTasks(projectId).filter((t) => t.key !== key))
}

export function readUnread(projectId: number): number[] {
  try {
    return (
      (JSON.parse(localStorage.getItem(UNREAD_KEY) || '{}') as Record<string, number[]>)[
        String(projectId)
      ] || []
    )
  } catch {
    return []
  }
}

export function markUnread(projectId: number, conversationId: number) {
  const ids = readUnread(projectId)
  if (!ids.includes(conversationId)) {
    const all = JSON.parse(localStorage.getItem(UNREAD_KEY) || '{}') as Record<string, number[]>
    all[String(projectId)] = [...ids, conversationId]
    localStorage.setItem(UNREAD_KEY, JSON.stringify(all))
  }
}

export function clearUnread(projectId: number, conversationId: number) {
  const ids = readUnread(projectId)
  if (ids.includes(conversationId)) {
    const all = JSON.parse(localStorage.getItem(UNREAD_KEY) || '{}') as Record<string, number[]>
    all[String(projectId)] = ids.filter((i) => i !== conversationId)
    localStorage.setItem(UNREAD_KEY, JSON.stringify(all))
  }
}

/** 角标数：追踪中任务 + 未读（同会话去重） */
export function notifyCountOf(projectId: number): number {
  const tracked = readTasks(projectId).map((t) => t.conversationId)
  const extra = readUnread(projectId).filter((id) => !tracked.includes(id))
  return tracked.length + extra.length
}

/**
 * 检查单个任务是否完成（静默，不弹提示不跳转）。
 * 返回：完成的会话 ID（未完成 null）。完成时移除任务并记未读。
 * 僵尸判定：消息数没变且会话在任务发起后无更新 → 移除（不计未读）。
 */
export async function checkTaskSilent(projectId: number, t: AiTask): Promise<number | null> {
  if (t.conversationId) {
    const { data } = await getAIConversationMessages(projectId, t.conversationId)
    const count = data.messages.filter((m) => m.role === 'assistant').length
    if (count <= t.assistantCount) return null
    removeTask(projectId, t.key)
    markUnread(projectId, t.conversationId)
    return t.conversationId
  }
  // 新会话：按会话列表 updated_at 定位结果会话。
  // ⚠️ parseUtc：updated_at 是无时区 UTC，裸 Date.parse 按本地时区解析会慢
  // 8 小时，与 t.startedAt（真实 epoch）比较时 5 秒窗口整体错位，会漏判完成。
  const { data } = await listAIConversations(projectId, 'template')
  const hit = data.find(
    (cv) => cv.updated_at && parseUtc(cv.updated_at).getTime() >= t.startedAt - 5000,
  )
  if (!hit) return null
  removeTask(projectId, t.key)
  markUnread(projectId, hit.id)
  return hit.id
}
