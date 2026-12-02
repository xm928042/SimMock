/**
 * 统一入口 补充示例 hint 与请求级 page_state 的纯函数层。
 *
 * 设计口径：
 * buildGenerationHint：用户填写的补充示例 → 发给生成模型的固定前缀文本；
 * 空文本返回空串（等同「直接生成」）；整体截断到 4000，保证发送值不超上限；
 * nextPendingHint：pendingHint 的唯一状态迁移（刷新/取消/成功清空、失败沿用）；
 * hint 只存在于组件内存，不写 localStorage/sessionStorage，刷新即丢；
 * pageStateRecord：PageState interface → 请求级 Record 的形状收窄。直接赋值
 * 会触发 TS2322，桥状态是 interface，不能当 Record<string, unknown> 传。
 *
 * 这里的三个中文前缀是**发给模型的提示词标签**（后端也用固定中文标签拼 intent），
 * 不是界面文案；界面可见的标题/按钮/计数全部走 i18n。
 */
import type { PageState } from '../stores/assistantPageBridge.ts'

/** 与后端 truncate_generation_hint 同口径的硬上限。 */
export const GENERATION_HINT_MAX_CHARS = 4000

export type GenerationTemplateMode = 'request' | 'expected'
export type PendingHintPhase =
  | 'submit'
  | 'send-failed'
  | 'send-success'
  | 'reload'
  | 'cancel'

const TEMPLATE_REQUEST_PREFIX = '示例请求：\n'
const TEMPLATE_EXPECTED_PREFIX = '期望示例（只参照结构，不要原样返回）：\n'
const SQL_PREFIX = '补充示例 / 上下文：\n'

/**
 * 拼装发送给生成模型的 hint。
 *
 * 先 trim 文本，再拼固定标签，最后对**整体** slice —— 若先截文本再拼标签，
 */
export function buildGenerationHint(
  capability: string,
  text: string,
  templateMode: GenerationTemplateMode,
): string {
  const trimmed = text.trim()
  if (!trimmed) return ''
  let prefix: string
  if (capability === 'generate_template') {
    prefix = templateMode === 'expected' ? TEMPLATE_EXPECTED_PREFIX : TEMPLATE_REQUEST_PREFIX
  } else if (capability === 'generate_sql') {
    prefix = SQL_PREFIX
  } else {
    // generation_hint 只属于模板/SQL 生成；其它能力（如 generate_pre_steps）不弹浮层。
    return ''
  }
  return `${prefix}${trimmed}`.slice(0, GENERATION_HINT_MAX_CHARS)
}

/**
 * pendingHint 的唯一状态机。
 *
 * dock 不把迁移散落在各分支里：提交换入、失败沿用、成功/刷新/取消清空。
 * `send-failed` 返回原值是为了让用户点重试时不用重新填一遍示例。
 */
export function nextPendingHint(current: string, phase: PendingHintPhase): string {
  if (phase === 'send-failed') return current
  if (phase === 'submit') return current.trim()
  return ''
}

/**
 * 请求级 page_state 的形状转换。
 *
 * 只做浅拷贝：不增删字段、不做持久化、不写日志、不进 AIMessage.context / meta /
 * 会话历史。桥的 PageState 是 interface，直接赋给 `Record<string, unknown>` 会
 * TS2322；显式收窄让调用点保持类型安全。
 */
export function pageStateRecord(state: PageState | null): Record<string, unknown> | null {
  return state == null ? null : { ...state } as Record<string, unknown>
}
