/**
 * ActionCard 渲染守卫（第五轮审计 MIN-6 变异 B/F 的盲区）。
 *
 * 为什么单独一个脚本：`ai-assistant-actions.test.mts` 只读源码文本，抓不到
 * 两类真实回归——
 *   1. 删掉审计 I-5 的目标披露 UI（模板少四段插值），键名还在脚本里，全绿；
 *   2. 把 `isSqlCard` 换成裸 `card.capability === 'sql'`，通道判定与 dock 漂移。
 *
 * 这里**编译 SFC 模板**再看 render 产物：只有 UI 真的在，编译结果里才会出现
 * `card.project_name` 这样的字段访问；文本里写满键名而模板没渲染，是不算的。
 *
 * 变异锚点（必须各自变红）：
 *   - 删掉四段目标披露 → 第 2-5 条红；
 *   - 删掉必需前置步骤警告 → 第 6 条红；
 *   - `routeDiffCard(props.card) === 'sql'` 改成 `props.card.capability === 'sql'`
 *     → 第 7/8 条红。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { compileTemplate, parse } from '@vue/compiler-sfc'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const src = readFileSync(`${root}src/components/assistant/ActionCard.vue`, 'utf8')
const { descriptor, errors: parseErrors } = parse(src, { filename: 'ActionCard.vue' })

yes(parseErrors.length === 0, `SFC 解析无错误（${parseErrors.length} 条）`)
if (!descriptor.template || !descriptor.scriptSetup) {
  console.error('✗ ActionCard.vue 缺 template / script setup')
  process.exit(1)
}

const compiled = compileTemplate({
  source: descriptor.template.content,
  filename: 'ActionCard.vue',
  id: 'action-card-guard',
})
yes((compiled.errors ?? []).length === 0,
  `模板编译无错误（${(compiled.errors ?? []).length} 条）`)

const render = compiled.code
const setup = descriptor.scriptSetup.content
const dockCode = readFileSync(`${root}src/components/assistant/AiAssistantDock.vue`, 'utf8')
const storeCode = readFileSync(`${root}src/stores/assistant.ts`, 'utf8')
// reason 分流的 i18n 成对断言要用两份 locale 源码。
const zhLocale = readFileSync(`${root}src/locales/zh-CN/aiAssistant.ts`, 'utf8')
const enLocale = readFileSync(`${root}src/locales/en/aiAssistant.ts`, 'utf8')

// 预览失败必须提供恢复入口；恢复动作只能重新调用服务端 preview，不能签票或 apply。
yes(render.includes('actionPreviewRetry'),
  '预览失败状态渲染重新核对按钮')
yes(/emit\([\"']retry[\"']\)/.test(render),
  '重新核对按钮派发 retry 事件')
yes(setup.includes("(e: 'retry'): void"),
  'ActionCard 显式声明 retry 事件')
yes(dockCode.includes("@action-retry="),
  '消息层把 retry 事件接入 dock')
yes(/hydrateActionCard,/.test(storeCode),
  'dock 可调用 store 的 preview-only hydrateActionCard')
yes(/catch\s*\{\s*\/\/ fetch\/SSE 传输异常/.test(storeCode),
  'SSE 传输异常被转换为失败结果，避免输入草稿因异常丢失')

// ---------------------------------------------------------------------------
// 确认面披露（审计 I-5）：四个目标字段必须真的渲染出来
// ---------------------------------------------------------------------------
// 「确认的清单 = 执行的清单」靠这几个字段让用户核对；只给 id 等于没披露。
for (const field of ['project_name', 'api_path', 'example_name', 'datasource_name']) {
  yes(render.includes(`card.${field}`),
    `模板渲染目标披露字段 card.${field}（删掉该段 UI 必须红）`)
}
yes(render.includes('card.name'), '模板渲染操作名称 card.name')
// 试运行两态：通过要明说，未通过要警告（不能让用户以为没试跑过）
yes(render.includes('card.run_ok'), '模板渲染试运行结果 card.run_ok')
// 副作用披露：新建操作会作为**必需**前置步骤，失败会连带公开 mock
yes(render.includes("actionSqlRequiredStep"),
  '模板渲染「必需前置步骤」副作用警告')

// ---------------------------------------------------------------------------
// C4/C8 共用 vs SQL 专属（走模板 AST，不靠文本顺序猜）
// ---------------------------------------------------------------------------
// diff 卡被 C4（模板）与 C8（SQL）共用。目标披露是**两者都需要**的——
// 只写在 `v-if="isSqlCard"` 里，模板卡就看不到自己改的是哪个示例。
// 反过来，试运行两态 / 前置步骤警告是 SQL 专属，不该在模板卡上出现。

interface AstNode {
  type: number
  tag?: string
  props?: Array<{ type: number; name?: string; exp?: { content?: string } }>
  children?: AstNode[]
  content?: { content?: string } | string
}

const ast = descriptor.template.ast as unknown as AstNode | undefined

function walk(node: AstNode | undefined, visit: (n: AstNode) => void) {
  if (!node) return
  visit(node)
  for (const c of node.children ?? []) walk(c, visit)
}

function gatedByIsSqlCard(node: AstNode): boolean {
  return (node.props ?? []).some(
    (p) => p.type === 7 && p.name === 'if'
      && String(p.exp?.content ?? '').includes('isSqlCard'),
  )
}

/** 子树里所有插值/文本内容拼起来（用于判断某字段是否被这个条件挡住）。 */
function subtreeText(node: AstNode): string {
  const parts: string[] = []
  walk(node, (n) => {
    if (n.type === 5 && typeof n.content === 'object') {
      parts.push(String(n.content?.content ?? ''))
    } else if (n.type === 2) {
      parts.push(String(n.content ?? ''))
    }
  })
  return parts.join(' ')
}

const DISCLOSURE = ['project_name', 'api_path', 'example_name', 'datasource_name']
const gatedFields: string[] = []
const gatedSqlOnly: string[] = []
walk(ast, (n) => {
  if (n.type !== 1 || !gatedByIsSqlCard(n)) return
  const text = subtreeText(n)
  for (const f of DISCLOSURE) {
    if (text.includes(`card.${f}`)) gatedFields.push(f)
  }
  if (text.includes('card.run_ok') || text.includes('actionSqlRequiredStep')) {
    gatedSqlOnly.push(n.tag ?? '?')
  }
})

yes(gatedFields.length === 0,
  gatedFields.length === 0
    ? '目标披露不在 isSqlCard 条件内（C4 模板卡也看得到）'
    : `目标披露被 SQL 专属条件挡住：${gatedFields.join(', ')}`)
yes(gatedSqlOnly.length > 0,
  '试运行两态 / 前置步骤警告仍限定在 SQL 卡（C4 不跑 SQL、不挂前置步骤）')

// ---------------------------------------------------------------------------
// C5 前置步骤清单 + 生成说明的归属（审计 I-4）
// ---------------------------------------------------------------------------
// C5 的 after 是 `[{"op_id": 1}, ...]`——只有裸数字，用户没法核对
// 「7 是不是查订单」。服务端下发 steps_detail（id→名字），卡片必须渲染。
// 生成说明（explain）同理：C4/C5/C8 三种 diff 卡都该显示，只放在
// SQL 分支里等于模板卡看不到「为什么这么改」。
yes(render.includes('card.steps_detail'), '模板渲染 C5 前置步骤清单 card.steps_detail')

// 只断言「字段访问出现在编译产物里」不够：把 v-if 改成字面量 false
// （或任何恒假条件）时字段还在，卡片却永远不显示——这正是形状守卫
// 最常见的假绿。改成钉**驱动条件**：那个元素的 v-if 必须引用 steps_detail。
let stepsDetailDriven = false
walk(ast, (n) => {
  if (n.type !== 1) return
  const drives = (n.props ?? []).some(
    (p) => p.type === 7 && p.name === 'if'
      && String(p.exp?.content ?? '').includes('steps_detail'),
  )
  if (drives) stepsDetailDriven = true
})
yes(stepsDetailDriven,
  '前置步骤清单的 v-if 由 card.steps_detail 驱动（不是恒假）')

let stepsInSqlOnly = false
let explainInSqlOnly = false
walk(ast, (n) => {
  if (n.type !== 1 || !gatedByIsSqlCard(n)) return
  const t = subtreeText(n)
  if (t.includes('card.steps_detail')) stepsInSqlOnly = true
  if (t.includes('card.explain')) explainInSqlOnly = true
})
yes(!stepsInSqlOnly, '前置步骤清单不在 SQL 专属条件内（C5 卡也要看到）')
yes(!explainInSqlOnly, '生成说明不只属于 SQL 卡（C4/C5 也要能看到）')

// ---------------------------------------------------------------------------
// 通道判定与 dock 同源（审计 I-3 / 变异 B）
// ---------------------------------------------------------------------------
yes(/routeDiffCard\(\s*props\.card\s*\)/.test(setup),
  'isSqlCard 走共享纯函数 routeDiffCard(props.card)')
yes(setup.includes("=== 'sql'"),
  'isSqlCard 只在通道为 sql 时成立（不按 capability 裸判）')
yes(!/card\.capability\s*===\s*'sql'/.test(setup),
  '组件不自己实现「是不是 SQL 卡」的判据（避免与 dock 漂移）')

// 注：grantScopeText 的能力/动作映射允许按 capability 取键——那是**文案**，
// 不是通道判定；上面第 3 条只禁止拿 capability 判「是不是 SQL 卡」。

// ---------------------------------------------------------------------------
// 写回结果的 reason 分流（T9 fix round 2 P1-5 / Ruling 24）
// ---------------------------------------------------------------------------
// cancelled/run_failed 是终态不是失败：不弹红色「写回失败」（actionApplyFailed）；
// run_failed 还**不能禁用卡片**（res.ok 为 false，applied 不得置真）。
const applyFn = setup.slice(setup.indexOf('async function applyToPage'), setup.indexOf('const retryRequested'))
yes(applyFn.length > 0, '能切出 applyToPage 函数体')
yes(/res\.reason === 'cancelled'[\s\S]{0,120}actionApplyCancelled/.test(applyFn),
  'cancelled 分流到中性提示（不进红色失败分支）')
yes(/res\.reason === 'run_failed'[\s\S]{0,120}actionFillRunFailed/.test(applyFn),
  'run_failed 分流到「填入成功但运行失败」终态（不进红色失败分支）')
yes(/if \(res\.ok\) applied\.value = true/.test(applyFn),
  '只有 res.ok 才置 applied（run_failed/cancelled 不禁用卡片，可重试）')
const reasonIdxCancelled = applyFn.indexOf("res.reason === 'cancelled'")
const reasonIdxFailed = applyFn.indexOf("ElMessage.error(t('aiAssistant.actionApplyFailed'))")
yes(reasonIdxCancelled >= 0 && reasonIdxCancelled < reasonIdxFailed,
  '失败兜底分支必须排在 cancelled/run_failed 之后（先分流终态再兜底红）')
for (const key of ['actionApplyCancelled', 'actionFillRunFailed']) {
  yes(zhLocale.includes(`${key}:`) && enLocale.includes(`${key}:`),
    `i18n 键 ${key} 中英成对`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
