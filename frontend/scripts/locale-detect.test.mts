/**
 * 界面语言检测、BCP 47 谈判与账号同步守卫。
 *
 * 判据来自 `src/locales/index.ts` 与 `src/locales/negotiate.ts` 契约：
 *   1. 本地显式选择（localStorage['simmock:lang']）优先；
 *   2. 否则按 navigator.languages 做 BCP 47 谈判（_ → -、大小写归一、zh/yue* → zh-CN、en* → en）；
 *   3. 全部非中英或无 window（Node/构建期）→ 兜底 en；隐私模式不抛；
 *   4. syncLocaleFromUser 以账号设置为准，且在公共电脑无登出换号时隔离上个账号缓存。
 *
 * 跑法：cd frontend && node --experimental-strip-types --import ./scripts/register-guard-hook.mjs scripts/locale-detect.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import {
  detectLocale,
  i18n,
  matchSupportedLocale,
  negotiateLocale,
  syncLocaleFromUser,
} from '../src/locales/index.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

type NavLike = { language: string; languages?: string[] }

const store = new Map<string, string>()
function installStorage(getItem?: (key: string) => string | null) {
  Object.defineProperty(globalThis, 'localStorage', {
    value: {
      getItem: getItem ?? ((key: string) => store.get(key) ?? null),
      setItem: (key: string, value: string) => { store.set(key, value) },
      removeItem: (key: string) => { store.delete(key) },
    },
    configurable: true,
  })
}
function installNavigator(nav: NavLike) {
  Object.defineProperty(globalThis, 'navigator', { value: nav, configurable: true })
}
function reset(opts: { saved?: string; ownerId?: string; nav: NavLike }) {
  store.clear()
  if (opts.saved !== undefined) store.set('simmock:lang', opts.saved)
  if (opts.ownerId !== undefined) store.set('simmock:lang-uid', opts.ownerId)
  Object.defineProperty(globalThis, 'window', { value: {}, configurable: true })
  installStorage()
  installNavigator(opts.nav)
}

/* ============ 1) 显式选择优先 ============ */
console.log('\n== 1) 显式选择优先 ==')
{
  reset({ saved: 'en', nav: { language: 'zh-CN', languages: ['zh-CN'] } })
  yes(detectLocale() === 'en', '保存 en + 浏览器 zh → en（显式选择不被覆盖）')

  reset({ saved: 'zh-CN', nav: { language: 'en-US', languages: ['en-US'] } })
  yes(detectLocale() === 'zh-CN', '保存 zh-CN + 浏览器 en → zh-CN')

  reset({ saved: 'fr', nav: { language: 'en-US', languages: ['en-US'] } })
  yes(detectLocale() === 'en', '★非法保存值不复用，回落到浏览器语言 en')

  reset({ saved: 'EN', nav: { language: 'zh-CN', languages: ['zh-CN'] } })
  yes(detectLocale() === 'zh-CN', '★保存值只认精确枚举（EN 不复用，回落浏览器）')
}

/* ============ 2) 浏览器语言 BCP 47 谈判 ============ */
console.log('\n== 2) 浏览器语言 BCP 47 谈判 ==')
{
  reset({ nav: { language: 'en-US', languages: ['en-US', 'zh-CN'] } })
  yes(detectLocale() === 'en', 'en-US → en')

  reset({ nav: { language: 'zh-TW', languages: ['zh-TW', 'en-US'] } })
  yes(detectLocale() === 'zh-CN', 'zh-TW → zh-CN（中文语族优先）')

  reset({ nav: { language: 'zh_CN', languages: ['zh_CN'] } })
  yes(detectLocale() === 'zh-CN', 'zh_CN（下划线写法）归一化后命中 zh-CN')

  reset({ nav: { language: 'en_GB', languages: ['en_GB', 'zh-CN'] } })
  yes(detectLocale() === 'en', 'en_GB（下划线写法）归一化后命中 en')

  reset({ nav: { language: 'zh-Hans', languages: ['zh-Hans'] } })
  yes(detectLocale() === 'zh-CN', 'zh-Hans → zh-CN')

  reset({ nav: { language: 'yue-HK', languages: ['yue-HK', 'en'] } })
  yes(detectLocale() === 'zh-CN', 'yue-HK（粤语）→ zh-CN')

  reset({ nav: { language: 'ja-JP', languages: ['ja-JP', 'en-US'] } })
  yes(detectLocale() === 'en', '首个不支持（ja）时继续看后续 en')

  reset({ nav: { language: 'ms-MY', languages: ['ms-MY', 'zh-CN'] } })
  yes(detectLocale() === 'zh-CN', '首个不支持（ms）时继续看后续 zh-CN')

  reset({ nav: { language: 'ja-JP', languages: ['ja-JP'] } })
  yes(detectLocale() === 'en', '★全部非中英（ja）→ 兜底 en（不再强行中文）')

  reset({ nav: { language: 'de-DE', languages: ['de-DE', 'fr-FR'] } })
  yes(detectLocale() === 'en', '★全部非中英（de/fr）→ 兜底 en')

  reset({ nav: { language: 'EN-gb', languages: ['EN-gb'] } })
  yes(detectLocale() === 'en', '浏览器标签大小写不敏感')

  yes(matchSupportedLocale('*') === null, '通配符 * 不算命中具体语言')
  yes(negotiateLocale(['fr', 'de']) === 'en', 'negotiateLocale 纯非中英兜底 en')
}

/* ============ 3) navigator.languages 缺失时的退化路径 ============ */
console.log('\n== 3) 退化路径 ==')
{
  reset({ nav: { language: 'en-US' } })
  yes(detectLocale() === 'en', '★languages 缺失时回落到 navigator.language')

  reset({ nav: { language: 'en-US', languages: [] } })
  yes(detectLocale() === 'en', '★languages 为空数组时回落到 navigator.language')

  reset({ nav: { language: 'zh-CN', languages: [] } })
  yes(detectLocale() === 'zh-CN', '空 languages + 中文 language → zh-CN')

  reset({ nav: { language: '', languages: [] } })
  yes(detectLocale() === 'en', '★浏览器内空语言 → 兜底 en')

  store.clear()
  Object.defineProperty(globalThis, 'window', { value: {}, configurable: true })
  installStorage(() => { throw new Error('SecurityError: localStorage denied') })
  installNavigator({ language: 'zh-CN', languages: ['zh-CN'] })
  let threw = false
  let locale = ''
  try { locale = detectLocale() } catch { threw = true }
  yes(!threw && locale === 'zh-CN', '★localStorage 读取抛错（隐私模式）不冒泡，仍按浏览器语言')
}

/* ============ 4) syncLocaleFromUser（账号设置优先 + 换号隔离） ============ */
console.log('\n== 4) syncLocaleFromUser ==')
{
  // 4a) 账号明确设置为 zh-CN，覆盖本地 en 缓存与英文浏览器
  reset({ saved: 'en', ownerId: '9', nav: { language: 'en-US', languages: ['en-US'] } })
  syncLocaleFromUser({ id: 1, locale: 'zh-CN' })
  yes(i18n.global.locale.value === 'zh-CN', '★账号偏好 zh-CN 覆盖本地 en 缓存')
  yes(store.get('simmock:lang') === 'zh-CN' && store.get('simmock:lang-uid') === '1', '同步更新缓存与归属 uid')

  // 4b) 新建用户（locale=null）在无登出换号场景下不串用上个账号（id=1）的缓存
  reset({ saved: 'zh-CN', ownerId: '1', nav: { language: 'ja-JP', languages: ['ja-JP'] } })
  syncLocaleFromUser({ id: 2, locale: null })
  yes(i18n.global.locale.value === 'en', '★异主换号 + 新用户 null：清掉上个账号缓存，按新用户浏览器（ja→en）')
  yes(!store.has('simmock:lang') && !store.has('simmock:lang-uid'), '异主缓存已被清除，且不写死覆盖')

  // 4c) 新建用户（locale=null）无本地缓存，跟随中文浏览器但不写死 localStorage
  reset({ nav: { language: 'zh-CN', languages: ['zh-CN'] } })
  syncLocaleFromUser({ id: 3, locale: null })
  yes(i18n.global.locale.value === 'zh-CN', '新用户（locale=null）跟随中文浏览器')
  yes(!store.has('simmock:lang'), '未显式选择时不写入 simmock:lang')
}

/* ============ 5) i18n 初始化确实接线到 detectLocale ============ */
console.log('\n== 5) i18n 初始化接线 ==')
{
  const source = readFileSync(
    fileURLToPath(new URL('../src/locales/index.ts', import.meta.url)),
    'utf8',
  )
  const code = source
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^\s*\/\/.*$/gm, '')
  yes(/createI18n\(\s*\{[\s\S]{0,200}?locale:\s*detectLocale\(\)/.test(code),
    '★createI18n 的初始 locale 由 detectLocale() 提供（不是写死）')
}

/* ============ 6) 非浏览器环境 ============ */
console.log('\n== 6) 非浏览器环境 ==')
{
  delete (globalThis as unknown as Record<string, unknown>).window
  let threw = false
  let locale = ''
  try { locale = detectLocale() } catch { threw = true }
  yes(!threw && locale === 'zh-CN', '★无 window（Node/构建期）不抛错，保持测试基线 zh-CN（浏览器内兜底 en）')
}

console.log(`\n${pass} 条通过 / ${fails} 条失败`)
process.exit(fails === 0 ? 0 : 1)
