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

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
