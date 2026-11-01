/**
 * 统一助手写操作完成后的页面刷新信号。
 *
 * 背景（2026-11-01 真实 UI 实测）：助手 dock 应用模板/SQL 后，当前工作台
 * 页面不会重新拉取 example——编辑器与「Pre-steps」页签停在旧数据，而
 * Save 按钮仍可点。后端已改为落 ai_apply 版本（旧编辑器再保存会 409），
 * 但页面显示仍然骗人，所以应用成功后广播一次「哪个 example 变了」，
 * 由当前页决定是否安全刷新（编辑器有未保存修改时只提示、不覆盖）。
 */
export interface AssistantAppliedDetail {
  /** 能力名（response_template / pre_steps / sql …），仅用于日志与调试。 */
  capability: string
  /** 动作所属项目；跨项目页面收到时直接忽略。 */
  project_id: number | null
  /** 受影响的示例 id；C8 新建操作时是挂载的目标示例。 */
  example_id: number | null
}

export const ASSISTANT_APPLIED_EVENT = 'mp-assistant-applied'

/** 应用成功后广播；非浏览器环境（测试）静默跳过。 */
export function emitAssistantApplied(detail: AssistantAppliedDetail): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(ASSISTANT_APPLIED_EVENT, { detail }))
}

/** 订阅；返回取消函数（组件卸载时必须调用，避免重复监听）。 */
export function onAssistantApplied(
  handler: (detail: AssistantAppliedDetail) => void,
): () => void {
  if (typeof window === 'undefined') return () => {}
  const listener = (event: Event) => {
    handler((event as CustomEvent<AssistantAppliedDetail>).detail)
  }
  window.addEventListener(ASSISTANT_APPLIED_EVENT, listener)
  return () => window.removeEventListener(ASSISTANT_APPLIED_EVENT, listener)
}
