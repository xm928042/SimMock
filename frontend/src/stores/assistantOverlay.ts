/**
 * 全局 AI 助手：当前打开的弹窗/抽屉栈。
 *
 * 页面路由只能描述「在哪个页面」；数据银行操作弹窗、放大窗口等浮层是叠加在
 * 页面之上的第二层上下文。各浮层在自己的可见状态变化时通过
 * `useAssistantOverlay` 注册；后打开的排在上面，助手取栈顶作为 overlay。
 *
 * 只存稳定的 key（见 utils/assistantPageContext.ts），不存标题文本——
 * 文本会随语言/数据变化，且会绕过后端白名单。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import type { AssistantOverlayKey } from '@/utils/assistantPageContext'

export interface AssistantOverlayEntry {
  /** 组件实例的唯一标识（同一 key 可被多个实例复用，如多个 BankOpDialog）。 */
  id: string
  key: AssistantOverlayKey
}

export const useAssistantOverlayStore = defineStore('assistantOverlay', () => {
  const entries = ref<AssistantOverlayEntry[]>([])
  const current = computed<AssistantOverlayEntry | null>(
    () => entries.value[entries.value.length - 1] ?? null,
  )

  /** 注册/更新一个浮层；重复调用同一 id 视为「重新置顶」。 */
  function show(id: string, key: AssistantOverlayKey): void {
    const index = entries.value.findIndex((item) => item.id === id)
    if (index >= 0) entries.value.splice(index, 1)
    entries.value.push({ id, key })
  }

  function hide(id: string): void {
    const index = entries.value.findIndex((item) => item.id === id)
    if (index >= 0) entries.value.splice(index, 1)
  }

  return { entries, current, show, hide }
})
