/**
 * 把「某个弹窗/抽屉现在开着」注册给全局 AI 助手。
 *
 * 用法（组件 setup 内）：
 *   useAssistantOverlay(() => dialogVisible.value, 'bank-op')
 *
 * `active` 用 getter 而不是 ref：各组件可见状态有的是 prop、有的是 computed、
 * 有的是 ref，统一成 getter 调用方最省事。`key` 也可传 getter，便于同一浮层
 * 在「新建/编辑」等形态间切换标签。
 *
 * id 按调用计数生成：同一组件可能同时挂多个浮层（如 ProjectVarsView 的变量
 * 编辑与已选弹窗），同一浮层也可能有多个实例（BankOpDialog 在抽屉与接口页
 * 各挂一个）。用固定字符串会让后开的实例顶掉前一个、前一个关闭时误删后一个。
 *
 * `flush: 'sync'` 是刻意的：嵌套浮层（如 BankOpDialog 里再开 CodeExpandDialog）
 * 的注册顺序必须与打开顺序一致，栈顶才是用户眼前那一层。onScopeDispose 兜住
 * v-if 直接卸载（关闭动画未走完）的情况，避免陈旧上下文留在栈里。
 */
import { onScopeDispose, watch } from 'vue'

import { useAssistantOverlayStore } from '@/stores/assistantOverlay'
import type { AssistantOverlayKey } from '@/utils/assistantPageContext'

let nextOverlayId = 0

export function useAssistantOverlay(
  active: () => boolean,
  key: AssistantOverlayKey | (() => AssistantOverlayKey),
): void {
  const store = useAssistantOverlayStore()
  const id = `overlay-${++nextOverlayId}`
  const readKey = typeof key === 'function' ? key : () => key

  watch(
    [active, readKey],
    ([open]) => {
      if (open) store.show(id, readKey())
      else store.hide(id)
    },
    { immediate: true, flush: 'sync' },
  )

  onScopeDispose(() => store.hide(id))
}
