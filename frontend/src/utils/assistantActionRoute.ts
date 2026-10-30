/**
 * 确认卡的通道分派与 SQL 载荷构造（纯函数，node 可直接跑）。
 *
 * 为什么单独成模块：这两处是「确认 A 执行 B」的结构性前提——
 *   1. 分派错了会把 SQL 当响应模板写进示例（审计 I-3：字段被清掉时
 *      默认回落模板通道，后端会照单全收）；
 *   2. 载荷构造错了会让 preview / 签票 / apply 三处摘要对不上，
 *      或者悄悄用错字段（审计 I-8：只钉关键词的文本断言抓不住这两类）。
 * 放在组件/store 闭包里就只能靠字符串匹配守着；抽出来才能用真值表与
 * 完整对象断言把它们钉死。
 */
import type { ActionCardState } from '@/api/aiAssistant'

/** diff 卡的载荷通道。`reject` = 字段缺失/自相矛盾/未知能力，默认不执行。 */
export type DiffRoute = 'sql' | 'template' | 'reject'

/** 模板类能力的既有命名（C4 响应模板 / C5 前置步骤）。 */
const TEMPLATE_CAPABILITIES = new Set(['response_template', 'pre_steps'])

/**
 * 决定一张 diff 卡走哪条通道。
 *
 * 默认拒绝：认不出来就什么都不执行，而不是猜一个最像的——猜错的代价是
 * 把一份 SQL 写进响应模板（或反过来），两种都真实落库。
 */
export function routeDiffCard(
  card: Pick<ActionCardState, 'capability' | 'payload_kind'>,
): DiffRoute {
  const kind = card.payload_kind
  if (kind === 'sql' || card.capability === 'sql') {
    // 自相矛盾（SQL 能力配模板载荷）不替任何一方说话
    return kind === undefined || kind === 'sql' ? 'sql' : 'reject'
  }
  if (kind === 'response_body' || kind === 'pre_steps') return 'template'
  // 老卡/未声明载荷通道：只有能力明确属于模板类才放行
  if (kind === undefined && card.capability
      && TEMPLATE_CAPABILITIES.has(card.capability)) {
    return 'template'
  }
  return 'reject'
}

/** C5 前置步骤的元素形状（与 `api/examples.ts` 的 ExampleUpdate 同口径）。 */
export interface PreStep {
  op_id: number
  required?: boolean
  fallback?: Record<string, unknown>
}

/**
 * 把 C5 卡片上的 `after`（JSON 文本）解析成 pre_steps 数组。
 *
 * 返回 `null` = 不执行。卡片 `after` 是模型产物，而 preview / 签票 / apply
 * 三处都要求同一组 op_id——解析失败还发一个空数组，等于「确认了 A 执行 B」
 * （服务端会把前置步骤清空）。所以这里宁可失败，不做部分采纳。
 */
export function parsePreSteps(after: string | null | undefined): PreStep[] | null {
  if (typeof after !== 'string' || after.trim() === '') return null
  let parsed: unknown
  try {
    parsed = JSON.parse(after)
  } catch {
    return null
  }
  if (!Array.isArray(parsed) || parsed.length === 0) return null
  const out: PreStep[] = []
  for (const item of parsed) {
    if (typeof item !== 'object' || item === null || Array.isArray(item)) return null
    const opId = (item as Record<string, unknown>).op_id
    if (typeof opId !== 'number' || !Number.isInteger(opId) || opId <= 0) return null
    out.push(item as PreStep)
  }
  return out
}

/** C8 三处调用（preview / 签票 / apply）共用的载荷。 */
export interface SqlCardRequest {
  conversation_id: number
  project_id: number
  sql_text: string
  /** create 必填（1..100）；update 为 null = 不声明改名意图。 */
  name: string | null
  datasource_id: number | null
  bind_example_id: number | null
  operation_id: number | null
}

/**
 * 由卡片构造 SQL 载荷；前置条件不满足返回 `null`（调用方按失败处理）。
 *
 * 三处调用必须用**同一个**对象：服务端按这组字段重建载荷算摘要，
 * 少传/换值都会让签票或 apply 被拒（这是设计，不是缺陷）。
 */
export function buildSqlCardRequest(
  card: Pick<
    ActionCardState,
    'project_id' | 'after' | 'name' | 'datasource_id' | 'example_id' | 'operation_id'
  >,
  conversationId: number | null,
): SqlCardRequest | null {
  if (conversationId === null) return null
  const projectId = card.project_id ?? null
  const sqlText = card.after ?? ''
  const operationId = card.operation_id ?? null
  if (projectId === null || !sqlText) return null
  // create 必须带非空名称（人类 schema 1..100）；update 不带 name 表示
  // 「不声明改名的意图」，服务端跳过一致性比对。
  const name = operationId === null ? (card.name ?? '').trim() : null
  if (operationId === null && !name) return null
  return {
    conversation_id: conversationId,
    project_id: projectId,
    sql_text: sqlText,
    name,
    datasource_id: card.datasource_id ?? null,
    bind_example_id: operationId === null ? (card.example_id ?? null) : null,
    operation_id: operationId,
  }
}
