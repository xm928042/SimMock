/**
 * 系统设置页的双语消费守卫：`placeholder` 这一族也必须按当前语言取。
 *
 * ## 为什么需要
 * `get_effective_settings` 把 label / description / group 都做成双语（`*_en`），
 * 前端 `SystemSettingsView` 也各自走了取值 helper —— 唯独 `placeholder` 在
 * 2026-10-30 审计前是**原样透传中文**、模板直接 `:placeholder="it.placeholder"`，
 * 于是英文界面下 4 个输入框的空值提示仍是中文。
 *
 * 后端已补 `placeholder_en` 并有 `test_setting_placeholder_has_en` 钉住
 * 「声明了 placeholder 就必须有英文」。**这条守卫钉的是另一半**：
 * 后端给了，前端得真的用它。少了这一半，后端测试全绿、界面照旧中文。
 *
 * 判据不猜：直接断言模板里绑的是这个 helper 的返回值，且源码里不再出现
 * `placeholder` 与 `it.` 的裸绑定。
 *
 * 跑法：node --experimental-strip-types scripts/system-settings-i18n.test.mts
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

const read = (p: string): string => readFileSync(new URL(`../src/${p}`, import.meta.url), 'utf8')

const VIEW = 'views/SystemSettingsView.vue'
const API = 'api/systemSettings.ts'

const view = read(VIEW)
const api = read(API)

// ---- 1) 类型层：前端知道有 placeholder_en 这个字段 ----
yes(/placeholder_en\?: string/.test(api),
  `${API} 声明了 placeholder_en`, '缺类型时取值会退化成 any 或被漏用')

// ---- 2) 取值层：helper 存在且真读了 placeholder_en ----
const helper = view.match(/function placeholderOf\([\s\S]{0,400}?\n\}/)
yes(!!helper, `${VIEW} 有 placeholderOf helper`)
yes(!!helper && helper[0].includes('it.placeholder_en'),
  'placeholderOf 读的是 placeholder_en', helper ? helper[0] : '')
yes(!!helper && helper[0].includes("currentLocale.value === 'en'"),
  'placeholderOf 按当前语言判定（不是恒取英文）', helper ? helper[0] : '')

// ---- 3) 模板层：绑的是 helper，不是后端中文原值 ----
yes(view.includes(':placeholder="placeholderOf(it)"'),
  '模板绑 placeholderOf(it)')
// 反向：不许再出现裸绑定（含 `it.placeholder` 出现在 :placeholder 上的任何写法）
const naked = view.split('\n')
  .map((line, i) => [line, i + 1] as const)
  .filter(([line]) => /:placeholder="[^"]*\bit\.placeholder\b/.test(line))
yes(naked.length === 0,
  '模板里没有 :placeholder 直绑 it.placeholder',
  naked.map(([l, n]) => `${VIEW}:${n} ${l.trim()}`).join('\n    '))

// ---- 4) 后端设置保存期校验的键，过得了**真实闸门** ----
// 后端 `system_settings.py` 的 15 个 I18nValueError 键，英文界面下必须能真渲染。
// 为什么不在后端测：后端只能证明「字符串在目录文件里」，证明不了 intlify 真能
// 解析这个路径（带回退语言时 `te()` 甚至会骗人）。这里用真正被 errorText 用的
// 那个闸门跑一遍，且**逐键验证渲染结果不是键名本身**。
const backendSrc = readFileSync(
  new URL('../../backend/app/services/system_settings.py', import.meta.url), 'utf8')
const settingKeys = [...new Set(
  [...backendSrc.matchAll(/"(errors\.setting\.\w+)"/g)].map((m) => m[1]))]

yes(settingKeys.length >= 15,
  `后端引用了 ${settingKeys.length} 个 errors.setting.* 键`, settingKeys.join(', '))

const prev = i18n.global.locale.value
i18n.global.locale.value = 'en' as typeof prev
const notTranslated = settingKeys.filter((k) => !hasKeyInCurrentLocale(k))
const rendersKey = settingKeys.filter((k) => {
  const out = i18n.global.t(k, { p1: 'X', p2: 'Y', p3: 'Z', p4: 'W' })
  // 中文目录里必然含中文引号或汉字；英文渲染出汉字 = 回退成了中文
  return out === k || /[一-鿿]/.test(out)
})
i18n.global.locale.value = prev
yes(notTranslated.length === 0,
  '每个 errors.setting.* 键在 en 目录里都存在（闸门返回 true）', notTranslated.join(', '))
yes(rendersKey.length === 0,
  '每个键渲染出的是英文（不是键名、也不是中文）', rendersKey.join(', '))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)