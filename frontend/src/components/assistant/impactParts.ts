/**
 * 删除卡单行影响摘要：把后端 targets 里的计数翻成 i18n 文案。
 *
 * 为什么单独成文件：这段逻辑原先写在 ActionCard.vue 的 script setup 里，
 * 只列了 example/variable/api 三项。后端在后补上了级联删除的其余
 * 计数（目录/附件/评论/成员/Token/会话/数据源/上游快照/历史版本），
 * 卡片却仍然只显示三项 —— **用户确认的清单少于实际执行的清单**。
 *
 * 放在纯 TS 模块里，守卫可以直接调用它（而不是 grep 源码文本）：
 * 少一个字段、少一个文案键，`scripts/action-card-impact.test.mts` 当场红。
 */
import type { DeleteImpact } from '../../api/aiAssistant'

type ImpactTarget = DeleteImpact['targets'][number]
type Translate = (key: string, params: { n: number }) => string

/**
 * 计数键 = C7 target 的已知字段 ∪ V2 聚合 summary 的扩展字段。
 * `interface_variable_count` 只由 V2 目录树删除的 summary 下发
 * （resource_delete 的目录级联口径），C7 预览没有这个键，故不进
 * `DeleteImpact` 类型——两边共用的是这里的渲染清单。
 */
type CountKey = keyof ImpactTarget | 'interface_variable_count'

/** 展示顺序：先接口自身，再级联删除面。键名与后端字段逐字对应。 */
const COUNT_KEYS: ReadonlyArray<[CountKey, string]> = [
  ['api_count', 'aiAssistant.actionApis'],
  ['example_count', 'aiAssistant.actionExamples'],
  ['variable_count', 'aiAssistant.actionVariables'],
  // V2 目录树删除：挂在被删接口上的接口变量（BankVariable.api_id）也会被清。
  ['interface_variable_count', 'aiAssistant.actionInterfaceVariables'],
  ['operation_count', 'aiAssistant.actionOperations'],
  // V2 删除数据银行操作：目标自身与绑定的会话链（summary 与 C7 同一套名词）。
  ['bank_operation_count', 'aiAssistant.actionOperations'],
  ['ai_conversation_count', 'aiAssistant.actionConversations'],
  ['ai_message_count', 'aiAssistant.actionAiMessages'],
  ['ai_image_count', 'aiAssistant.actionAiImages'],
  // ai_action 不是删行：这些动作记录的 conversation_id 被置空。
  ['ai_action_count', 'aiAssistant.actionAiActions'],
  ['directory_count', 'aiAssistant.actionDirectories'],
  ['asset_count', 'aiAssistant.actionAssets'],
  ['comment_count', 'aiAssistant.actionComments'],
  ['member_count', 'aiAssistant.actionMembers'],
  ['token_count', 'aiAssistant.actionTokens'],
  ['conversation_count', 'aiAssistant.actionConversations'],
  ['datasource_count', 'aiAssistant.actionDatasources'],
  ['upstream_snapshot_count', 'aiAssistant.actionUpstreamSnapshots'],
  ['datasource_preset_grant_count', 'aiAssistant.actionDatasourcePresetGrants'],
  ['datasource_user_grant_count', 'aiAssistant.actionDatasourceUserGrants'],
  ['ai_capability_grant_count', 'aiAssistant.actionAiCapabilityGrants'],
  ['version_count', 'aiAssistant.actionVersions'],
  ['example_version_count', 'aiAssistant.actionExampleVersions'],
]

/** 只列非零计数：0 项不占位置，也避免「0 个评论」这种噪音。 */
export function impactParts(tg: ImpactTarget, t: Translate): string[] {
  return impactPartsFromCounts(tg, t)
}

/**
 * 同一份计数文案的通用入口：V2 删除步骤的 `impact.summary` 是聚合后的
 * `{ example_count: n, ... }`，形状与 C7 target 相同但只有计数。
 * 两条删除入口必须显示同一套名词，否则用户会看到两份「影响范围」。
 *
 * ``step_reference_count`` 刻意不在这里：它统计「将失效的引用」而不是
 * 删除行，由删除卡的风险行单独渲染（见 TaskStepCard 的 references 行）。
 */
export function impactPartsFromCounts(
  counts: Readonly<Record<string, unknown>>, t: Translate,
): string[] {
  const parts: string[] = []
  for (const [field, key] of COUNT_KEYS) {
    const n = counts[field]
    if (typeof n === 'number' && n > 0) parts.push(t(key, { n }))
  }
  return parts
}

/** 测试与守卫用的键清单：新增计数必须同时补文案（两侧 locale）。 */
export const IMPACT_I18N_KEYS: readonly string[] = COUNT_KEYS.map(([, key]) => key)
