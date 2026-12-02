/**
 * prefill 结构 → flat ApplyPayload 的唯一映射。
 *
 * 后端 build_prefill_payload（tools.py）输出：
 * { prefill: { kind, identity, display, fields } }
 * workflow 把它整体写进 step.output_json；这里消费 step.output.prefill。
 *
 * 契约（不得漂移）：
 * ApplyPayload 是 **flat** 的（extends PageIdentity）：identity 逐字段摊平
 * 到顶层，绝不加 identity 嵌套（R26）。
 * page_token_hint → payload.page_token（可能为 null → bridge 回落实体匹配）；
 * 不把 page_token_hint 原样透传（生产 ApplyPayload 不含该键，R26）。
 * fields 是整单代填载荷（T9 的 BankOpDialog 按 bankOpPrefillPayload 归一）：
 * 这里原样浅拷贝透传，**不复制七字段归一化**（单一真源在 bankOpDraftApply），
 * 也绝不丢 fields（删 fields → 整单代填用例红）。
 * fields.sql_text 同步进顶层 sql（旧单 SQL 消费路径的兼容形状）；20k SQL
 * 不得截断。
 * datasource_id 保持 number（String 化会让执行器拿字符串 id 查数据源）。
 *
 * 非法/缺失 prefill → null：TaskStepCard 拿到 null 不消费、不弹成功 toast。
 * kind 白名单与后端 apply_mode.py 的 PREFILL_TOOL_NAMES 同源（bank_op 是
 * 后端 kind 字面量；example_editor 当前没有 prefill 语义，防御性收口）。
 */

import type { ApplyPayload } from '../stores/assistantPageBridge.ts'
import type { PageIdentity } from './assistantPageMatch.ts'

/** 后端 prefill 结构（tools.build_prefill_payload 的内层）。 */
export interface StepPrefill {
  kind: unknown
  identity: unknown
  page_token_hint?: unknown
  display?: unknown
  fields?: unknown
}

/** 与 apply_mode.py PREFILL_TOOL_NAMES 同源的前端 kind 白名单。 */
const PREFILL_KINDS = new Set(['bank_op'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/** apply 失败的 reason → 是否应走 handoff 打开目标弹窗重试。
 *
 * 白名单**恰好**三个「目标弹窗不可用/不匹配」类：
 *   - no_provider：目标弹窗已关；
 *   - mismatch：打开的是别的操作；
 *   - ambiguous：双开无法消歧。
 * 其余 reason（cancelled / prefill_failed / readonly / unsupported_mode /
 * missing_sql / run_failed / no_handler / apply_failed）都表示弹窗已开或
 * 载荷/权限问题：handoff 会经抽屉 openOpDialog 关闭再重开目标弹窗，丢弃
 * 未保存编辑并再次确认，必须留在卡片内展示「待填入」。
 */
export function shouldHandoffPrefillFailure(reason: string | undefined | null): boolean {
  return reason === 'no_provider' || reason === 'mismatch' || reason === 'ambiguous'
}

export function toApplyPayload(prefill: StepPrefill | null | undefined): ApplyPayload | null {
  // 后端 payload 是 dict 序列化产物，结构上就是 Record；先按 unknown 收窄。
  if (!isRecord(prefill as unknown)) return null
  const p: Record<string, unknown> = { ...(prefill as unknown as Record<string, unknown>) }
  const kind = p.kind
  const identity = p.identity
  const fields = p.fields
  // 缺 identity / fields / kind 不在白名单 → 无法定位页面或空载荷，一律 null。
  if (typeof kind !== 'string' || !PREFILL_KINDS.has(kind)) return null
  if (!isRecord(identity)) return null
  if (!isRecord(fields)) return null
  if (!('project_id' in identity) && !('operation_id' in identity) && !('api_id' in identity)
    && !('example_id' in identity) && !('datasource_id' in identity)) {
    return null
  }

  const pageToken = typeof p.page_token_hint === 'string' && p.page_token_hint !== ''
    ? p.page_token_hint
    : null
  const sql = typeof fields.sql_text === 'string' ? fields.sql_text : ''
  const display = isRecord(p.display)
    ? { ...p.display }
    : null

  // kind 不是 ApplyPayload 的字段：bridge.apply(kind, mode, payload) 的第一参
  // 已承载它，payload 里携带会污染 flat 契约（R26）。
  return {
    // identity 摊平（flat，无嵌套）：数字/空值原样，bridge 自己做匹配。
    ...(identity as unknown as PageIdentity),
    page_token: pageToken,
    sql,
    // fields 的七字段归一化由 T9 的 bankOpPrefillPayload（BankOpDialog 消费侧）
    // 完成；这里只原样透传，不复判据也不丢字段（R26）。
    fields: fields as unknown as ApplyPayload['fields'],
    display: display as unknown as ApplyPayload['display'],
  }
}
