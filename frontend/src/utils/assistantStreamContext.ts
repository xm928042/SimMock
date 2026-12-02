/**
 * /stream 的 context 组装。
 *
 * 为什么单独抽成纯函数：原先 context 由 `send()` 里的 IIFE 现场拼装，守卫只能
 * 做源码正则；把「请求级字段绝不进入 context」这条边界放到可执行函数里，
 * 守卫才能用哨兵真跑并证伪。store.send 必须复用本函数，不得另写第二份组装。
 *
 * 契约：
 * `base == null` → `{ route: '', items: [] }`（与旧 IIFE 一致）；
 * 选区所属 client_id 在托盘里 → 返回浅拷贝并并入 selection；
 * 选区不在托盘 → 调一次 `onSelectionIgnored`（提示用户），返回原 context；
 * 第三参 `_requestFields`（pageState / generationHint）**故意不读取**：
 * 它们只能出现在 /stream 载荷顶层，不能写进 context / meta / 日志 / 历史。
 * 传参是为了让守卫能把哨兵喂给真实入口，验证这条负向边界。
 */
import type { AssistantContext } from '@/api/aiAssistant'

/* 编辑器选区锚点（一次性并入 context，发送即清空）。 */
export interface AssistantStreamSelection {
  client_id: string
  example_id?: number
  field: 'response_template'
  start: number
  end: number
  text: string
}

/* （R45）：/stream 的请求级字段，只允许出现在载荷顶层。 */
export interface AssistantRequestLevelFields {
  pageState?: Record<string, unknown> | null
  generationHint?: string
}

export type AssistantStreamContext = AssistantContext & {
  selection?: AssistantStreamSelection
}

export function buildAssistantStreamContext(
  base: AssistantContext | null | undefined,
  selection: AssistantStreamSelection | null,
  // 下划线前缀表示这是「只用于契约验证、实现不得读取」的参数。
  _requestFields: AssistantRequestLevelFields = {},
  onSelectionIgnored: () => void = () => {},
): AssistantStreamContext {
  const resolved = base ?? { route: '', items: [] }
  if (selection && resolved.items?.some(
    it => it.client_id === selection.client_id,
  )) {
    return { ...resolved, selection }
  }
  if (selection) onSelectionIgnored()
  return resolved
}
