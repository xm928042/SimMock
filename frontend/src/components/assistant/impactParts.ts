/**
 * 删除卡单行影响摘要：把后端 targets 里的计数翻成 i18n 文案。
 *
 * 为什么单独成文件：这段逻辑原先写在 ActionCard.vue 的 script setup 里，
 * 只列了 example/variable/api 三项。后端在审计后补上了级联删除的其余
 * 计数（目录/附件/评论/成员/Token/会话/数据源/上游快照/历史版本），
 * 卡片却仍然只显示三项 —— **用户确认的清单少于实际执行的清单**。
 *
 * 放在纯 TS 模块里，守卫可以直接调用它（而不是 grep 源码文本）：
 * 少一个字段、少一个文案键，`scripts/action-card-impact.test.mts` 当场红。
 */
import type { DeleteImpact } from '../../api/aiAssistant'

type ImpactTarget = DeleteImpact['targets'][number]
type Translate = (key: string, params: { n: number }) => string

/** 展示顺序：先接口自身，再级联删除面。键名与后端字段逐字对应。 */
const COUNT_KEYS: ReadonlyArray<[keyof ImpactTarget, string]> = [
  ['api_count', 'aiAssistant.actionApis'],
  ['example_count', 'aiAssistant.actionExamples'],
  ['variable_count', 'aiAssistant.actionVariables'],
  ['operation_count', 'aiAssistant.actionOperations'],
  ['directory_count', 'aiAssistant.actionDirectories'],
  ['asset_count', 'aiAssistant.actionAssets'],
  ['comment_count', 'aiAssistant.actionComments'],
  ['member_count', 'aiAssistant.actionMembers'],
  ['token_count', 'aiAssistant.actionTokens'],
  ['conversation_count', 'aiAssistant.actionConversations'],
  ['datasource_count', 'aiAssistant.actionDatasources'],
  ['upstream_snapshot_count', 'aiAssistant.actionUpstreamSnapshots'],
  ['ai_config_count', 'aiAssistant.actionAiConfigs'],
  ['ai_config_grant_count', 'aiAssistant.actionAiConfigGrants'],
  ['ai_config_user_grant_count', 'aiAssistant.actionAiConfigUserGrants'],
  ['datasource_preset_grant_count', 'aiAssistant.actionDatasourcePresetGrants'],
  ['datasource_user_grant_count', 'aiAssistant.actionDatasourceUserGrants'],
  ['ai_capability_grant_count', 'aiAssistant.actionAiCapabilityGrants'],
  ['version_count', 'aiAssistant.actionVersions'],
  ['example_version_count', 'aiAssistant.actionExampleVersions'],
]

/** 只列非零计数：0 项不占位置，也避免「0 个评论」这种噪音。 */
export function impactParts(tg: ImpactTarget, t: Translate): string[] {
  const parts: string[] = []
  for (const [field, key] of COUNT_KEYS) {
    const n = tg[field]
    if (typeof n === 'number' && n > 0) parts.push(t(key, { n }))
  }
  return parts
}

/** 测试与守卫用的键清单：新增计数必须同时补文案（两侧 locale）。 */
export const IMPACT_I18N_KEYS: readonly string[] = COUNT_KEYS.map(([, key]) => key)
