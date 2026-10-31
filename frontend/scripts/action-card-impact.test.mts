/**
 * 删除确认卡「影响摘要」守卫（2026-11-01，级联删除审计）。
 *
 * 缺陷：后端 deletion_impact_preview 在审计后补上了级联删除的各类计数
 * （目录/附件/评论/成员/Token/会话/数据源/上游快照/历史版本），但卡片仍只
 * 显示 example/variable/api 三项。用户确认的清单少于实际执行的清单 ——
 * 这正是「确认 A 实际执行 B」的形态。
 *
 * 这里直接调用纯函数 impactParts（不是 grep 源码文本）：
 *   - 每个后端字段都要出现在输出里；
 *   - 每个文案键在 zh-CN / en 两侧都必须存在；
 *   - 0 / undefined 不显示；
 *   - ActionCard.vue 必须真的调用它（否则函数写好了但 UI 没用上）。
 *
 * 变异锚点（必须各自变红）：
 *   - COUNT_KEYS 删掉任意一行 → 对应用例红；
 *   - 只补 zh-CN 不补 en → 文案存在性用例红；
 *   - ActionCard.vue 改回手写三项 → 接线用例红。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { impactParts, IMPACT_I18N_KEYS } from '../src/components/assistant/impactParts.ts'
import zhCN from '../src/locales/zh-CN/aiAssistant.ts'
import en from '../src/locales/en/aiAssistant.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const t = (key: string, params: { n: number }) => `${key}=${params.n}`

/** 后端 deletion_impact_preview 目前会给出的全部计数字段。 */
const FIELDS = [
  'api_count', 'example_count', 'variable_count', 'operation_count',
  'directory_count', 'asset_count', 'comment_count', 'member_count',
  'token_count', 'conversation_count', 'datasource_count',
  'upstream_snapshot_count', 'version_count', 'example_version_count',
  'ai_config_count', 'ai_config_grant_count', 'ai_config_user_grant_count',
  'datasource_preset_grant_count', 'datasource_user_grant_count',
  'ai_capability_grant_count',
] as const

console.log('\n== 1) 每个计数字段都进影响摘要 ==')
{
  const target: Record<string, number> = {}
  FIELDS.forEach((f, i) => { target[f] = i + 1 })
  const parts = impactParts(target as never, t)
  yes(parts.length === FIELDS.length,
    `${FIELDS.length} 类计数全部展示（实际 ${parts.length} 类）`)
  for (const [i, field] of FIELDS.entries()) {
    yes(parts.some((p) => p.endsWith(`=${i + 1}`)),
      `${field} 的数值进入摘要`)
  }
}

console.log('\n== 2) 0 / 缺失不占位置 ==')
{
  const parts = impactParts(
    { api_count: 0, example_count: undefined, variable_count: 2 } as never, t)
  yes(parts.length === 1 && parts[0].endsWith('=2'),
    '只展示非零计数（0 与 undefined 都被跳过）')
}

console.log('\n== 3) 文案键在 zh-CN / en 两侧都存在 ==')
{
  yes(IMPACT_I18N_KEYS.length === FIELDS.length,
    `文案键数量与字段数量一致（${IMPACT_I18N_KEYS.length}/${FIELDS.length}）`)
  for (const key of IMPACT_I18N_KEYS) {
    const short = key.replace(/^aiAssistant\./, '')
    yes(typeof (zhCN as Record<string, string>)[short] === 'string',
      `zh-CN 有 ${short}`)
    yes(typeof (en as Record<string, string>)[short] === 'string',
      `en 有 ${short}`)
  }
}

console.log('\n== 4) ActionCard.vue 真的用了 impactParts ==')
{
  const src = readFileSync(
    fileURLToPath(new URL('../src/components/assistant/ActionCard.vue', import.meta.url)),
    'utf8',
  )
  yes(src.includes("from './impactParts'"), 'ActionCard 导入了 impactParts')
  yes(/impactParts\(tg, t\)/.test(src), 'impactLine 调用 impactParts(tg, t)')
  yes(/\{\{\s*impactLine\(tg\)\s*\}\}/.test(src), '模板把 impactLine(tg) 渲染到删除卡')
}

console.log(`\n${fails === 0 ? '全部通过' : `${fails} 条失败`}（${pass} 通过）`)
process.exit(fails === 0 ? 0 : 1)
