/**
 * 删除确认卡「影响摘要」守卫（2026-11-01 级联删除审计；2026-11-19 契约化）。
 *
 * 缺陷历史：后端补齐了级联删除的各类计数，卡片却只显示 example/variable/api
 * 三项 —— 用户确认的清单少于实际执行的清单。旧守卫在前端手写了第二份
 * FIELDS，只是把清单抄了一遍：后端删/改一个键，前端永远绿。
 *
 * 现在的真源是跨语言契约 ``contracts/impact-count-keys.json``：
 *   - ``keys``：前端必须展示的全部计数键；
 *   - ``producers``：后端每个生产者的精确键集合（后端测试
 *     ``test_impact_count_contract.py`` 从行为收集并双向比对）；
 *   - ``legacy_unproduced``：声明了但无人产出的死键登记区（原 3 个
 *     ``ai_config_*`` 已在 17d85701 清理，当前为空；机制保留）。
 *
 * 本文件断言：
 *   1. COUNT_KEYS（用 TypeScript AST 从 impactParts.ts 读出，**不手抄**）
 *      与 fixture ``keys`` 双向相等：不缺、不多；
 *   2. impactParts / impactPartsFromCounts 对每个键都有输出；
 *   3. 每个输出指向的 i18n 键在 zh-CN / en 两侧都存在；
 *   4. 0 / undefined 不占位置；
 *   5. 组件的**编译产物**（@vue/compiler-sfc 的 compileScript /
 *      compileTemplate）真的引用 impactLine / impactParts / references
 *      风险行 —— 不是 grep 源码文本。
 *
 * 变异锚点（必须各自变红）：
 *   - fixture 加假键 → 「COUNT_KEYS 双向相等」红；
 *   - COUNT_KEYS 删 interface_variable_count → 同上红；
 *   - 后端删一个 count 键 → 后端契约测试红（前端不感知，这是另一侧）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import ts from 'typescript'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'

import {
  impactParts,
  impactPartsFromCounts,
  IMPACT_I18N_KEYS,
} from '../src/components/assistant/impactParts.ts'
import zhCN from '../src/locales/zh-CN/aiAssistant.ts'
import en from '../src/locales/en/aiAssistant.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const t = (key: string, params: { n: number }) => `${key}|${params.n}`

const contract = JSON.parse(readFileSync(
  fileURLToPath(new URL('../../contracts/impact-count-keys.json', import.meta.url)),
  'utf8',
)) as { keys: string[]; legacy_unproduced: string[] }

const CONTRACT_KEYS = contract.keys

/** 用 TypeScript AST 读 COUNT_KEYS 的键名：不依赖源码文本形状。 */
function readCountKeys(): string[] {
  const path = fileURLToPath(
    new URL('../src/components/assistant/impactParts.ts', import.meta.url))
  const source = ts.createSourceFile(
    'impactParts.ts', readFileSync(path, 'utf8'),
    ts.ScriptTarget.Latest, true)
  let found: string[] | null = null
  const visit = (node: ts.Node): void => {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === 'COUNT_KEYS') {
      if (found !== null) throw new Error('COUNT_KEYS 声明了不止一次')
      let init: ts.Expression | undefined = node.initializer
      while (init && (ts.isAsExpression(init) || ts.isSatisfiesExpression(init))) {
        init = init.expression
      }
      if (!init || !ts.isArrayLiteralExpression(init)) {
        throw new Error('COUNT_KEYS 的初始化式不是数组字面量，守卫需要更新解析形状')
      }
      found = init.elements.map((el) => {
        if (!ts.isArrayLiteralExpression(el) || !ts.isStringLiteral(el.elements[0])) {
          throw new Error('COUNT_KEYS 的每一项必须形如 [字符串字段, 字符串文案键]')
        }
        return el.elements[0].text
      })
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
  if (found === null) throw new Error('impactParts.ts 里找不到 COUNT_KEYS')
  return found
}

const COUNT_KEYS = readCountKeys()

console.log('\n== 1) COUNT_KEYS 与契约 keys 双向相等 ==')
{
  const contractSet = new Set(CONTRACT_KEYS)
  const frontSet = new Set(COUNT_KEYS)
  yes(COUNT_KEYS.length === frontSet.size, 'COUNT_KEYS 无重复键')
  const missing = CONTRACT_KEYS.filter((k) => !frontSet.has(k))
  const extra = COUNT_KEYS.filter((k) => !contractSet.has(k))
  yes(missing.length === 0, `契约要求但 COUNT_KEYS 缺失: [${missing.join(', ')}]`)
  yes(extra.length === 0, `COUNT_KEYS 契约之外的多余键: [${extra.join(', ')}]`)
  yes(COUNT_KEYS.length === CONTRACT_KEYS.length,
    `键数量一致（${COUNT_KEYS.length}/${CONTRACT_KEYS.length}）`)
}

console.log('\n== 2) 每个键都进影响摘要（两个入口） ==')
{
  const target: Record<string, number> = {}
  CONTRACT_KEYS.forEach((key, i) => { target[key] = i + 1 })
  const parts = impactParts(target as never, t)
  yes(parts.length === CONTRACT_KEYS.length,
    `${CONTRACT_KEYS.length} 类计数全部展示（实际 ${parts.length} 类）`)
  for (const [i, key] of CONTRACT_KEYS.entries()) {
    yes(parts.some((p) => p.endsWith(`|${i + 1}`)), `${key} 的数值进入摘要`)
    const one = impactPartsFromCounts({ [key]: 1 }, t)
    yes(one.length === 1 && one[0].startsWith('aiAssistant.') && one[0].endsWith('|1'),
      `impactPartsFromCounts 单独渲染 ${key}`)
  }
}

console.log('\n== 3) 每个输出指向的文案键在 zh-CN / en 两侧都存在 ==')
{
  yes(IMPACT_I18N_KEYS.length === COUNT_KEYS.length,
    `文案键数量与字段数量一致（${IMPACT_I18N_KEYS.length}/${COUNT_KEYS.length}）`)
  for (const key of CONTRACT_KEYS) {
    const rendered = impactPartsFromCounts({ [key]: 1 }, t)
    if (rendered.length !== 1) { yes(false, `${key} 没有可检查的文案键`); continue }
    const i18nKey = rendered[0].slice(0, rendered[0].lastIndexOf('|'))
    const short = i18nKey.replace(/^aiAssistant\./, '')
    yes(typeof (zhCN as Record<string, string>)[short] === 'string',
      `${key} → zh-CN 有 ${short}`)
    yes(typeof (en as Record<string, string>)[short] === 'string',
      `${key} → en 有 ${short}`)
  }
}

console.log('\n== 4) 0 / 缺失不占位置 ==')
{
  const parts = impactParts(
    { api_count: 0, example_count: undefined, variable_count: 2 } as never, t)
  yes(parts.length === 1 && parts[0].endsWith('|2'),
    '只展示非零计数（0 与 undefined 都被跳过）')
}

console.log('\n== 5) 组件编译产物真的引用影响摘要与风险行 ==')
{
  const compileSfc = (rel: string) => {
    const filename = fileURLToPath(new URL(rel, import.meta.url))
    const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename })
    if (errors.length) throw new Error(`${rel} 模板解析失败: ${errors.join('; ')}`)
    if (!descriptor.template) throw new Error(`${rel} 没有 template`)
    const script = compileScript(descriptor, { id: 'impact-guard' })
    const template = compileTemplate({
      source: descriptor.template.content, filename, id: 'impact-guard',
    })
    if (template.errors.length) {
      throw new Error(`${rel} 模板编译失败: ${template.errors.join('; ')}`)
    }
    return { script: script.content, render: template.code }
  }

  const action = compileSfc('../src/components/assistant/ActionCard.vue')
  yes(/\bimpactParts\(/.test(action.script),
    'ActionCard setup 产物调用 impactParts')
  yes(/\bimpactLine\b/.test(action.render), 'ActionCard 渲染产物引用 impactLine')

  const step = compileSfc('../src/components/assistant/TaskStepCard.vue')
  yes(/\bimpactPartsFromCounts\(/.test(step.script),
    'TaskStepCard setup 产物调用 impactPartsFromCounts')
  yes(/\bimpactLine\b/.test(step.render), 'TaskStepCard 渲染产物引用 impactLine')
  yes(/\breferences\b/.test(step.render),
    'TaskStepCard 渲染产物引用 references 风险行')
  yes(/v2ImpactStepRefs/.test(step.render),
    'TaskStepCard 渲染产物使用 v2ImpactStepRefs 文案')
}

console.log('\n== 6) references 风险行的类型契约与文案 ==')
{
  const v2Types = readFileSync(
    fileURLToPath(new URL('../src/api/aiAssistantV2.ts', import.meta.url)),
    'utf8',
  )
  yes(/references\?: V2StepReference\[\]/.test(v2Types),
    'V2StepImpact 声明 references 字段')
  yes(typeof (zhCN as Record<string, string>).v2ImpactStepRefs === 'string',
    'zh-CN 有 v2ImpactStepRefs')
  yes(typeof (en as Record<string, string>).v2ImpactStepRefs === 'string',
    'en 有 v2ImpactStepRefs')
}

console.log(`\n${fails === 0 ? '全部通过' : `${fails} 条失败`}（${pass} 通过）`)
process.exit(fails === 0 ? 0 : 1)
