/**
 * `message_key` / `error_key` 闸门守卫：两个新消费点不许用 `te()` 判键存在。
 *
 * ## 为什么需要
 * `locales/index.ts` 配了 `fallbackLocale: 'zh-CN'`，于是 `te(key)` 的语义是
 * 「当前语言**或回退语言**有就算有」。英文目录漏译某键时 `te()` 仍返回 true、
 * `t()` 渲染出**中文**——英文界面出现「英文句式 + 中文内容」的混句，比整句
 * 中文 message 更糟（用户会以为是翻译质量差，而不是意识到漏译）。
 *
 * `utils/errorText.ts` 早就踩过并改成 `hasKeyInCurrentLocale()`，
 * `error-text.test.mts` 的 8.19c/d 钉着那条。**但它只覆盖 appErrorText 一个函数**：
 * 2026-10-30 新加的两个消费点各自写了一份闸门，其中一个（AiAssistDrawer）
 * 第一版就写成了 `te()`。
 *
 * ## 这条守卫钉什么
 * 1. 行为：`hasKeyInCurrentLocale` 对「只在 zh 有」的键返回 false（与 te() 相反）。
 * 2. 源码：两个消费点都 import 并调用了它，且**没有** `te(` 形式的闸门。
 *
 * 跑法：node --experimental-strip-types --import ./scripts/register-guard-hook.mjs \
 *        scripts/i18n-key-gate.test.mts
 */
import { readFileSync } from 'node:fs'
import { i18n } from '../src/locales/index.ts'
import { hasKeyInCurrentLocale } from '../src/utils/errorText.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const read = (p: string) => readFileSync(new URL(`../src/${p}`, import.meta.url), 'utf8')

// ---- 1) 行为：闸门确实比 te() 严 ----
const prev = i18n.global.locale.value
i18n.global.mergeLocaleMessage('zh-CN', { errors: { __gateProbe: '只在中文有 {p1}' } })
i18n.global.locale.value = 'en'
yes(i18n.global.te('errors.__gateProbe' as never) === true,
  '前置条件：te() 对 zh-only 键返回 true（fallbackLocale 所致，正是缺陷）')
yes(hasKeyInCurrentLocale('errors.__gateProbe') === false,
  '★hasKeyInCurrentLocale 对 zh-only 键返回 false（en 界面不渲染中文模板）')
i18n.global.locale.value = 'zh-CN'
yes(hasKeyInCurrentLocale('errors.__gateProbe') === true,
  '中文界面下同一键返回 true（闸门不是"永远 false"）')
i18n.global.locale.value = prev

// ---- 2) 源码：两个消费点走对闸门 ----
const CASES: [string, string][] = [
  ['components/workbench/AiAssistDrawer.vue', 'AiAssistDrawer.errorText（meta.error_key）'],
  ['components/workbench/TryRunner.vue', 'TryRunner.stepsFailedTitle（body.message_key）'],
]
for (const [file, label] of CASES) {
  const src = read(file)
  yes(src.includes("from '@/utils/errorText'") && src.includes('hasKeyInCurrentLocale'),
    `${label} 用的是 hasKeyInCurrentLocale`, file)
  // 闸门形态不许是 te(...)。
  // ⚠️ 必须跳过**注释行**：这两个文件的注释里就在解释「为什么不能用 te()」，
  //   第一版没跳，注释本身把断言打红了（自证：守卫确实会抓 te(，但抓错了对象）。
  const teUses = src.split('\n')
    .map((line, i) => [line, i + 1] as const)
    .filter(([line]) => {
      const t = line.trim()
      if (t.startsWith('*') || t.startsWith('//') || t.startsWith('/*')) return false
      return /\bte\(/.test(line)
    })
  yes(teUses.length === 0,
    `${label} 没有 te( 形式的闸门`,
    teUses.map(([l, n]) => `${file}:${n} ${l.trim()}`).join('\n    '))
}

// ---- 3) 思考节点 note：第三个闸门消费点 ----
// 后端 `_set_progress` 现在带 `note_key` / `note_params`（思考面板的 stage 早已走
// STAGE_KEY，只有 note 是裸中文）。模板必须绑 `noteText(n)`，不能直接 `n.note`。
{
  const src = read('components/workbench/AiAssistDrawer.vue')
  yes(/function noteText\([\s\S]{0,400}?hasKeyInCurrentLocale\(k\)/.test(src),
    'AiAssistDrawer.noteText 用 hasKeyInCurrentLocale 判键', '')
  yes(src.includes('{{ noteText(n) }}'), '思考节点模板绑 noteText(n)')
  const bare = src.split('\n')
    .map((line, i) => [line, i + 1] as const)
    .filter(([line]) => /\{\{\s*n\.note\s*\}\}/.test(line))
  yes(bare.length === 0, '模板里没有直出 n.note',
    bare.map(([l, n]) => `AiAssistDrawer.vue:${n} ${l.trim()}`).join('\n    '))
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
