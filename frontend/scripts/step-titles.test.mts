/**
 * 依赖步骤展示名守卫（2026-11-07 UI 走查）。
 *
 * 走查发现：步骤卡直接 `step.depends_on.join(', ')`，把内部 step_key
 * （make_project）展示给普通用户，而同页的步骤标题、提案列表都已映射到
 * plan title。用户裁决：修正这处口径不一致。
 *
 * 钉三件事：
 *   1. 纯函数解析：step_key → plan title，缺 plan 回落 tool_name，再回落 key；
 *   2. 依赖不在 steps 列表但 plan 有标题时仍能解析；未知依赖回落 key 不空白；
 *   3. 组件模板不再直接 join step.depends_on（同口径回归防线）。
 */
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  dependencyTitlesOf,
  planStepsOf,
  stepTitleOf,
} from '../src/components/assistant/stepTitles.ts'
import { stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const plan = {
  steps: [
    { step_id: 'make_project', title: '创建项目', tool: 'project.create' },
    { step_id: 'make_api', title: '创建接口', tool: 'api.create' },
  ],
}
const steps = [
  { step_key: 'make_project', tool_name: 'project.create', depends_on: [] },
  { step_key: 'make_api', tool_name: 'api.create', depends_on: ['make_project'] },
]
const json = (value: unknown) => JSON.stringify(value)

console.log('== 纯函数：step_key → 展示名 ==')
yes(stepTitleOf(steps[1], plan) === '创建接口', 'plan 里的 title 优先')
yes(stepTitleOf(steps[1], {}) === 'api.create', '缺 plan 时回落 tool_name')
yes(stepTitleOf({ step_key: 'orphan' }, plan) === 'orphan', 'plan 与 tool_name 都缺时回落 step_key')
yes(json(planStepsOf(null)) === '[]', 'plan 不是对象时返回空数组')
yes(json(planStepsOf({ steps: 'oops' })) === '[]', 'steps 不是数组时返回空数组')

console.log('\n== 纯函数：依赖行展示名 ==')
yes(json(dependencyTitlesOf(steps[1], steps, plan)) === json(['创建项目']),
  '依赖行显示 plan title，而不是内部 step_key（make_project）')
yes(json(dependencyTitlesOf({ step_key: 'x', depends_on: [] }, steps, plan)) === '[]',
  '无依赖返回空数组')
yes(json(dependencyTitlesOf({ step_key: 'x', depends_on: ['make_api'] }, [], plan))
  === json(['创建接口']),
  '依赖不在 steps 列表但 plan 有标题时仍能解析')
yes(json(dependencyTitlesOf({ step_key: 'x', depends_on: ['ghost'] }, steps, plan))
  === json(['ghost']),
  '无法解析的依赖回落 step_key（不渲染空白）')
yes(json(dependencyTitlesOf(
  { step_key: 'x', depends_on: ['make_api', 'make_project'] }, steps, plan,
)) === json(['创建接口', '创建项目']), '多个依赖按原顺序逐个映射')

console.log('\n== TaskStepCard：依赖行不再暴露 step_key ==')
const cardPath = 'src/components/assistant/TaskStepCard.vue'
yes(existsSync(`${root}${cardPath}`), 'TaskStepCard.vue 存在')
const card = existsSync(`${root}${cardPath}`) ? stripComments(read(cardPath)) : ''
yes(/dependencyTitles\(step\)/.test(card), '模板依赖行经 dependencyTitles 渲染')
yes(!/depends_on\.join/.test(card), '模板不再直接 join step.depends_on')
yes(/from '@\/components\/assistant\/stepTitles'/.test(card),
  '组件从 stepTitles 导入纯函数（与步骤标题同一口径）')

console.log(`\n${pass} passed, ${fails} failed`)
if (fails) process.exit(1)
