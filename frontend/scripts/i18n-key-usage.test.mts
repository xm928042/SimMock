/**
 * 目录键使用守卫：代码里写到的每个 `命名空间.路径` 字面量，都必须在 zh-CN 与 en
 * 两份目录里真实存在。
 *
 * 为什么需要它（2026-10-29 实测）：`t('apiSteps.manageBankTYPO')` 改坏之后
 * `vue-tsc --noEmit` **退出码 0**（`i18n.global.t` 与 `useI18n().t` 的键类型
 * 在动态键场景下退化成 string），页面运行时直接把键名当文案渲染出来。
 * 也就是说：键名拼错是一个「编译器看不见、测试也不会红」的静默缺陷类。
 *
 * 判据（不做猜测：字面量首段必须是目录的顶层命名空间，才算一个键）：
 *   - 扫描 src/ 下全部 .ts/.vue/.mts（排除 src/locales 自己）；
 *   - 去掉注释后取所有引号字面量，保留形如 `ns.a.b`（首段是命名空间）的；
 *   - 在 zh-CN 与 en 两边逐段下钻，任一边缺这一条就失败。
 * 这条判据同时覆盖 `t('x')` 调用、`keypath="x"`、以及 `FORMAT_KEY`/`STAGE_KEY`
 * 这类「映射表里的键」（它们就是普通字符串字面量）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/i18n-key-usage.test.mts
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import zhCN from '../src/locales/zh-CN.ts'
import en from '../src/locales/en.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const NAMESPACES = new Set(Object.keys(zhCN))
/** 字面量是否长得像一个键：首段命中命名空间 + 至少两段 + 每段是普通标识符。 */
const KEY_RE = /^[a-zA-Z][\w]*(?:\.[\w-]+)+$/

function walk(dir: string): string[] {
  const out: string[] = []
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) {
      // src/locales 是目录本身，键的定义不算「使用」
      if (name !== 'locales') out.push(...walk(path))
      continue
    }
    if (/\.(ts|vue|mts)$/.test(name)) out.push(path)
  }
  return out
}

/** 去注释：块注释、整行 //、HTML 注释。注释里的 `xx.yy` 不是键。 */
function stripComments(text: string): string {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^\s*\/\/.*$/gm, '')
    .replace(/<!--[\s\S]*?-->/g, '')
}

function resolve(catalog: unknown, key: string): boolean {
  let cur: unknown = catalog
  for (const seg of key.split('.')) {
    if (!cur || typeof cur !== 'object') return false
    cur = (cur as Record<string, unknown>)[seg]
    if (cur === undefined) return false
  }
  return true
}

const files = walk(join(root, 'src'))
const used = new Map<string, string[]>() // key → 出现文件（去重）
for (const file of files) {
  const text = stripComments(readFileSync(file, 'utf8'))
  for (const m of text.matchAll(/(['"`])([^'"`\n]+)\1/g)) {
    const lit = m[2]
    if (!NAMESPACES.has(lit.split('.')[0])) continue
    if (!KEY_RE.test(lit)) continue
    const rel = file.slice(root.length)
    const list = used.get(lit) ?? []
    if (!list.includes(rel)) list.push(rel)
    used.set(lit, list)
  }
}

console.log(`\n== 1) 扫到的键字面量数量（防"正则静默失配 → 全绿"）==`)
/* 2026-10-29 基线 2357 条。守卫自己失配时这里会掉到 0，必须让它红而不是假绿。 */
yes(used.size >= 1000, `扫到 ${used.size} 个不同的键字面量（下限 1000）`)

console.log('\n== 2) 每条键在 zh-CN 里都存在 ==')
const missingZh = [...used].filter(([key]) => !resolve(zhCN, key))
yes(missingZh.length === 0, missingZh.length === 0
  ? `${used.size} 条全部存在`
  : `缺 ${missingZh.length} 条：\n     ${missingZh.slice(0, 20).map(([k, f]) => `${k}  ← ${f.join(', ')}`).join('\n     ')}`)

console.log('\n== 3) 每条键在 en 里都存在 ==')
const missingEn = [...used].filter(([key]) => !resolve(en, key))
yes(missingEn.length === 0, missingEn.length === 0
  ? `${used.size} 条全部存在`
  : `缺 ${missingEn.length} 条：\n     ${missingEn.slice(0, 20).map(([k, f]) => `${k}  ← ${f.join(', ')}`).join('\n     ')}`)

console.log('\n== 4) aiSqlPanel 六键定向白名单（R15/F3）==')
/* 旧 AI SQL 面板下线后，只有 captureMergeNote 仍消费这 6 个键。单独钉住它们：
 * 删 namespace 会让上面的字面量扫描直接跳过（假绿），所以这里既查命名空间存在，
 * 也逐键在 zh/en 两边解析，并要求使用时不得出现第六个以外的 aiSqlPanel 键。 */
const AI_SQL_PANEL_KEYS = [
  'capturedAdded', 'nameSep', 'conflictNames',
  'invalidNames', 'malformedSkipped', 'itemSep',
]
yes(Object.prototype.hasOwnProperty.call(zhCN, 'aiSqlPanel'),
  'aiSqlPanel 命名空间保留（删掉会让字面量扫描静默跳过）')
yes(Object.prototype.hasOwnProperty.call(en, 'aiSqlPanel'),
  'en 侧同样保留 aiSqlPanel 命名空间')
for (const key of AI_SQL_PANEL_KEYS) {
  yes(resolve(zhCN, `aiSqlPanel.${key}`) && resolve(en, `aiSqlPanel.${key}`),
    `aiSqlPanel.${key} 在 zh-CN 与 en 都存在`)
}
const aiSqlPanelUsed = [...used.keys()].filter((k) => k.startsWith('aiSqlPanel.'))
const allowed = new Set(AI_SQL_PANEL_KEYS.map((k) => `aiSqlPanel.${k}`))
yes(aiSqlPanelUsed.every((k) => allowed.has(k)),
  `运行期只引用白名单六键`, aiSqlPanelUsed.filter((k) => !allowed.has(k)).join(', '))
yes(AI_SQL_PANEL_KEYS.every((k) => aiSqlPanelUsed.includes(`aiSqlPanel.${k}`)),
  '六键都被代码真实引用（防只删使用、目录留死键）')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
