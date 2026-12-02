/**
 * Element Plus 类名少写字符守卫。
 *
 * 2026-11-07 实测发现：ProjectListView 的分段控件选择器写成
 *   `.scope-seg :deep(.el-radio-button__orig-radio:checked + .el-radio-button__inner)`
 * 少写了 "inal"。CSS 合法、构建通过、页面照常渲染，但规则**从未命中** ——
 * 浅色主题以为接管了选中态，实际一直是 Element Plus 的默认蓝。
 *
 * 判据（故意收窄，避免误报）：
 *   1. 真源 = element-plus 官方 CSS 里实际声明过的 `.el-*` 类名；
 *   2. 只抓「引用名是某个真实类名的连续子串」——即掉了字符的拼写错误；
 *   3. 不把「官方 CSS 里没有」直接判错：`.el-scrollbar__view`、`.el-tab-pane`
 *      这类类名只出现在 DOM、没有自身样式，属于合法用法。
 * 注释在提取前剥离，避免文档里的示例字符串干扰。
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const EP_CSS = join(root, 'node_modules/element-plus/dist/index.css')

yes(existsSync(EP_CSS), 'Element Plus 官方 CSS 存在（守卫的真源）')
if (!existsSync(EP_CSS)) {
  console.error(`缺少 ${EP_CSS}，无法校验；请先安装依赖`)
  process.exit(1)
}

const epCss = readFileSync(EP_CSS, 'utf8')
const epClasses = [...new Set(epCss.match(/\.el-[A-Za-z0-9_-]+/g) ?? [])].map((c) => c.slice(1))
yes(epClasses.length > 500, `EP 类名真源已加载（${epClasses.length} 个）`)

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name)
    if (statSync(full).isDirectory()) walk(full, out)
    else if (/\.(vue|css)$/.test(name)) out.push(full)
  }
  return out
}

function styleTextOf(file: string): string {
  const text = readFileSync(file, 'utf8')
  const scoped = file.endsWith('.vue')
    ? [...text.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map((m) => m[1]).join('\n')
    : text
  return scoped.replace(/\/\*[\s\S]*?\*\//g, '')
}

function isSubsequence(short: string, long: string): boolean {
  let i = 0
  for (const ch of long) {
    if (ch === short[i]) i++
    if (i === short.length) return true
  }
  return short.length === 0
}

const files = walk(join(root, 'src'))
const suspects: Array<{ file: string; cls: string; real: string }> = []
for (const file of files) {
  for (const m of styleTextOf(file).matchAll(/\.el-[A-Za-z0-9_-]+/g)) {
    const cls = m[0].slice(1)
    if (epClasses.includes(cls)) continue
    /* 漏字符的拼写错误：引用名是某个同 BEM 前缀真实类名的**子序列**
       （`el-radio-button__orig-radio` ⊂ `el-radio-button__original-radio`）。
       长度下限 8 避免 `.el-a` 这类噪声；只在同一前缀段内比较，降低误报。 */
    if (cls.length < 8) continue
    const seg = cls.split('__')[0]
    const real = epClasses.find((c) => c.startsWith(seg) && c !== cls && isSubsequence(cls, c))
    if (real) suspects.push({ file, cls: m[0], real: `.${real}` })
  }
}

yes(files.length > 20, `已扫描 ${files.length} 个样式文件`)
yes(
  suspects.length === 0,
  suspects.length === 0
    ? '样式里没有「少写字符」的 Element Plus 类名'
    : `发现疑似少写字符的 EP 类名：\n${suspects.map((s) => `  ${s.file.replace(root, '')}: ${s.cls}（最接近 ${s.real}）`).join('\n')}`,
)

console.log(`\n${pass} passed, ${fails} failed`)
if (fails > 0) process.exit(1)
