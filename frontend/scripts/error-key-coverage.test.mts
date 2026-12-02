/**
 * 错误键覆盖守卫：后端 errors_map.json 里的每个 key，两种语言都要能真的渲染出来。
 *
 * 为什么需要它（设计 §6.2 / §10）：
 *   - 后端给的是 `message_key` + `params`；前端 `te(key)` 查不到就退回中文 `message`。
 *     查不到不会报错、只会"英文界面里冒出一句中文"——正是最难发现的那种缺陷。
 *   - 目录是**生成**的（backend/scripts/i18n_errors.py gen），后端模板与目录之间
 *     只靠"记得重跑 gen"维系；这里用后端模板当期望值，逐条比对渲染结果。
 *
 * 检查什么：
 *   1. 两个 locale 都能 te() 到这个 key；
 *   2. 中文渲染结果 === 后端模板（把 {} 依序换成哨兵值）——目录与后端不漂移；
 *   3. 英文渲染结果保留同样的哨兵（参数名/顺序没写错）、不残留 `{p`;
 *   4. 英文渲染结果不含中文（英文界面不能冒出中文句子）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/error-key-coverage.test.mts
 */
import { readFileSync } from 'node:fs'
import { i18n } from '../src/locales/index.ts'
import enErrors from '../src/locales/en/errors.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) {
    pass += 1
    console.log(`✓ ${label}`)
  } else {
    fails += 1
    console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`)
  }
}

type Entry = { template: string; key: string; en: string }
const mapPath = new URL('../../backend/scripts/i18n/errors_map.json', import.meta.url)
const entries: Entry[] = JSON.parse(readFileSync(mapPath, 'utf8')).entries
const CJK_RE = /[㐀-䶿一-鿿豈-﫿]/

console.log(`\n== errors_map.json：${entries.length} 条 ==`)

function render(locale: 'zh-CN' | 'en', key: string, named: Record<string, string>): string {
  i18n.global.locale.value = locale
  return i18n.global.t(key, named)
}

const missingZh: string[] = []
const missingEn: string[] = []
const zhDrift: string[] = []
const enHoles: string[] = []
const enCjk: string[] = []
const enPlaceholderDrift: string[] = []

function placeholders(text: string): string[] {
  return [...text.matchAll(/\{(p\d+(?:_en)?)\}/g)].map((m) => m[1])
}

/** 在 en/errors.ts 的导出对象里按 i18n key 取原文。 */
function enMessage(key: string): unknown {
  const segments = key.split('.')
  if (segments[0] !== 'errors') return undefined
  let node: unknown = enErrors
  for (const segment of segments.slice(1)) {
    if (typeof node !== 'object' || node === null) return undefined
    node = (node as Record<string, unknown>)[segment]
  }
  return node
}

for (const e of entries) {
  const holes = (e.template.match(/\{\}/g) ?? []).length
  const named: Record<string, string> = {}
  for (let i = 1; i <= holes; i += 1) {
    named[`p${i}`] = `V${i}`
    // 双语参数的英文槽位（后端 params 同时下发 pN / pN_en）。
    named[`p${i}_en`] = `V${i}`
  }

  i18n.global.locale.value = 'zh-CN'
  const hasZh = i18n.global.te(e.key as never)
  i18n.global.locale.value = 'en'
  const hasEn = i18n.global.te(e.key as never)
  if (!hasZh) missingZh.push(e.key)
  if (!hasEn) missingEn.push(e.key)
  if (!hasZh || !hasEn) continue

  // 期望的中文 = 后端模板，把第 i 个 {} 换成 Vi（顺序替换，和后端 f-string 一致）
  let expected = e.template
  for (let i = 1; i <= holes; i += 1) expected = expected.replace('{}', `V${i}`)
  const gotZh = render('zh-CN', e.key, named)
  if (gotZh !== expected) {
    zhDrift.push(`${e.key}\n      期望 ${expected}\n      实际 ${gotZh}`)
  }

  // ⚠️ 2026-10-29 顺序一致性从"过度约束"改为**硬断言**。原注释写「英文可为语序
  //    重排参数，顺序一致是过度约束（首版就误红）」，举的例子是
  //    「API {p1} {p2}: step {p4} of {p3}」。实测那**正是缺陷本身**：
  //    p3=步骤名、p4=序号，英文写成 step {p4} of {p3} → 用户看到
  //    「step 2 of 请求体」。把缺陷当论据，判据就永远查不出它。
  //    改前全量实测：305 条里"集合相同但顺序不同"的**仅此 1 条**，即这个 bug，
  //    没有一条是正当重排 —— 所以顺序一致在现实语料上 0 误红。
  //    真要为语序重排参数时，改这里之前先想清楚：重排后读者还能不能看出
  //    哪个值是哪个槽？看不出就是互换，不是重排。
  // 读**原文** e.en 的 {pN} 序列，不从渲染结果反推：两个参数值偶然相同时
  // （如都是 "2"），哨兵就分不出谁是谁，反推会漏。
  // 双语参数 {pN_en} 归一化成 pN 再比顺序：它消费的仍是第 N 个中文槽位。
  const enOrder = [...e.en.matchAll(/\{(p\d+)(?:_en)?\}/g)].map((m) => m[1])
  const zhOrder = Array.from({ length: holes }, (_, i) => `p${i + 1}`)
  if (JSON.stringify(enOrder) !== JSON.stringify(zhOrder)) {
    enHoles.push(
      `${e.key} 占位顺序与中文不一致（zh ${zhOrder.join(',')} / en ${enOrder.join(',')}）\n      en: ${e.en}`,
    )
    continue
  }

  const gotEn = render('en', e.key, named)
  // 只查 "有没有残留 {p" 是不够的：vue-i18n 对**缺失的具名参数**渲染成空串，
  // 英文把 {p1} 写成 {p9} 时一个 `{p` 都不剩（M2 变异实测漏过）。
  // 所以按顺序找哨兵：参数名写错 → 对应 Vn 消失，立刻红。
  const markersOk = Array.from({ length: holes }, (_, i) => `V${i + 1}`)
    .every((m) => gotEn.includes(m))
  const leftover = gotEn.includes('{p') || gotEn.includes('{}')
  if (leftover || !markersOk) enHoles.push(`${e.key} → ${gotEn}`)
  if (CJK_RE.test(gotEn)) enCjk.push(`${e.key} → ${gotEn}`)

  // 渲染断言对 pN / pN_en 是等价的（测试同时注入两个哨兵），所以前端把
  // {p1_en} 写成 {p1} 时渲染照样通过——英文界面会拿到中文标签。这里直接
  // 比较**原文占位符形式**：errors_map 的 en 模板是后端唯一契约，前端 en
  // 目录必须使用同一组 pN/pN_en（顺序也一致）。
  const source = enMessage(e.key)
  if (typeof source !== 'string') {
    enPlaceholderDrift.push(`${e.key} 前端 en 目录没有字符串原文`)
  } else if (
    JSON.stringify(placeholders(source)) !== JSON.stringify(placeholders(e.en))
  ) {
    enPlaceholderDrift.push(
      `${e.key}\n      errors_map ${placeholders(e.en).join(',')}\n      前端 en  ${placeholders(source).join(',')}`,
    )
  }
}

yes(missingZh.length === 0, `中文目录不缺键（${missingZh.length} 缺失）`, missingZh.slice(0, 10).join(', '))
yes(missingEn.length === 0, `英文目录不缺键（${missingEn.length} 缺失）`, missingEn.slice(0, 10).join(', '))
yes(zhDrift.length === 0, `中文渲染与后端模板一致（${zhDrift.length} 条漂移）`, zhDrift.slice(0, 5).join('\n    '))
yes(enHoles.length === 0, `英文渲染无残留占位（${enHoles.length} 条）`, enHoles.slice(0, 10).join('\n    '))
yes(enCjk.length === 0, `英文渲染无中文（${enCjk.length} 条）`, enCjk.slice(0, 10).join('\n    '))
yes(enPlaceholderDrift.length === 0,
  `前端 en 占位符形式与 errors_map 一致（${enPlaceholderDrift.length} 条）`,
  enPlaceholderDrift.slice(0, 10).join('\n    '))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
