/**
 * 诊断码守卫：TemplateRenderError / ValidateIssue 的机器码 → `errors.<ns>.<code>`。
 *
 * 口径来自后端 `scripts/i18n/diagnostics_codes.json`（AST 生成的清单）：
 *   - stable：这个 code 的文案**唯一** → 目录里必须有键，且中文渲染要与后端原文
 *     逐字一致（只查"键存在"抓不到"键在、但转义/错字把文案改坏"）；
 *   - dynamic：文案里带着本次的数字/成员名 → 目录里**不许**有键。有键就会用
 *     泛泛的英文盖掉带细节的中文，属于信息损失，不是翻译。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/diagnostics-key-coverage.test.mts
 */
import { readFileSync } from 'node:fs'
import { i18n } from '../src/locales/index.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

type CodeInfo = { stable: boolean; sites: number; zh?: string }
const inventory = JSON.parse(
  readFileSync(new URL('../../backend/scripts/i18n/diagnostics_codes.json', import.meta.url), 'utf8'),
) as Record<'template' | 'validate', Record<string, CodeInfo>>

const CJK_RE = /[㐀-䶿一-鿿豈-﫿]/
const keyOf = (ns: string, code: string) => `errors.${ns}.${code}`

function has(key: string, locale: 'zh-CN' | 'en'): boolean {
  i18n.global.locale.value = locale
  return i18n.global.te(key as never)
}
function render(key: string, locale: 'zh-CN' | 'en'): string {
  i18n.global.locale.value = locale
  return i18n.global.t(key)
}

const missingZh: string[] = []
const missingEn: string[] = []
const zhDrift: string[] = []
const enBad: string[] = []
const keyedDynamic: string[] = []

for (const ns of ['template', 'validate'] as const) {
  for (const [code, info] of Object.entries(inventory[ns])) {
    const key = keyOf(ns, code)
    const zh = has(key, 'zh-CN')
    const en = has(key, 'en')
    if (!info.stable) {
      if (zh || en) keyedDynamic.push(`${key}（动态文案不该建键）`)
      continue
    }
    if (!zh) missingZh.push(key)
    if (!en) missingEn.push(key)
    if (!zh || !en) continue
    const gotZh = render(key, 'zh-CN')
    if (gotZh !== info.zh) {
      zhDrift.push(`${key}\n      期望 ${info.zh}\n      实际 ${gotZh}`)
    }
    const gotEn = render(key, 'en')
    // 花括号本身是正文（`${repeat(...)}`、`{"$if": ...}`），只查两样：
    // 残留未替换的 `{p` 占位、以及英文里混进中文。
    if (CJK_RE.test(gotEn) || gotEn.includes('{p')) enBad.push(`${key} → ${gotEn}`)
  }
}

const stableCount = Object.values(inventory)
  .reduce((n, codes) => n + Object.values(codes).filter((c) => c.stable).length, 0)

yes(missingZh.length === 0, `可翻译诊断码中文齐全（${stableCount} 条，缺 ${missingZh.length}）`, missingZh.join(', '))
yes(missingEn.length === 0, `可翻译诊断码英文齐全（缺 ${missingEn.length}）`, missingEn.join(', '))
yes(zhDrift.length === 0, `中文渲染与后端原文一致（${zhDrift.length} 条漂移）`, zhDrift.slice(0, 5).join('\n    '))
yes(enBad.length === 0, `英文渲染无中文、无残留花括号（${enBad.length} 条）`, enBad.slice(0, 5).join('\n    '))
yes(keyedDynamic.length === 0, `动态文案不建键（${keyedDynamic.length} 条）`, keyedDynamic.slice(0, 10).join('\n    '))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
