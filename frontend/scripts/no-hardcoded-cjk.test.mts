/**
 * CJK 棘轮守卫 — 用户可见的中文不允许再写回模板 / 脚本。
 *
 * 口径（设计 §10 / §10.2）：
 *   - 不用正则扫整文件：`.ts` 走 TypeScript AST（注释天然排除）；
 *     `.vue` 先用 `@vue/compiler-sfc` 拆 template 与 script，
 *     template 走模板 AST 的文本节点 / 静态属性值 / 指令表达式，
 *     script 走 TS AST。
 *   - 计数单位是“含中文的字符串字面量 / 文本节点”条数，按文件记基线；
 *     基线只能人工下调，新增中文会让本守卫变红。
 *   - `src/locales/` 是目录本体，不在守卫范围。
 *
 * 跑法：
 *   node --experimental-strip-types scripts/no-hardcoded-cjk.test.mts
 *   node --experimental-strip-types scripts/no-hardcoded-cjk.test.mts --update-baseline
 *   node --experimental-strip-types scripts/no-hardcoded-cjk.test.mts --list
 */
import { readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join, relative, sep } from 'node:path'
import ts from 'typescript'
import { parse as parseSfc } from '@vue/compiler-sfc'

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const SRC = join(ROOT, 'src')
const BASELINE_PATH = join(ROOT, 'scripts', 'i18n-cjk-baseline.json')
const ALLOWLIST_PATH = join(ROOT, 'scripts', 'i18n-cjk-allowlist.json')
const CATALOG_PREFIX = `src${sep}locales${sep}`

const CJK_RE = /[㐀-䶿一-鿿豈-﫿]/
const hasCJK = (s: string) => CJK_RE.test(s)

const args = new Set(process.argv.slice(2))
const UPDATE = args.has('--update-baseline')
const LIST = args.has('--list')

/* ---------- TypeScript / 模板 AST 收集 ---------- */

function collectTsStrings(source: string, out: string[]): void {
  const sf = ts.createSourceFile('x.ts', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const visit = (node: ts.Node): void => {
    const kind = node.kind
    if (
      ts.isStringLiteral(node) ||
      kind === ts.SyntaxKind.NoSubstitutionTemplateLiteral ||
      kind === ts.SyntaxKind.TemplateHead ||
      kind === ts.SyntaxKind.TemplateMiddle ||
      kind === ts.SyntaxKind.TemplateTail
    ) {
      const text = (node as ts.LiteralLikeNode).text
      if (hasCJK(text)) out.push(text)
    }
    ts.forEachChild(node, visit)
  }
  ts.forEachChild(sf, visit)
}

/** 模板表达式（`{{ ... }}` / `:prop="..."`）里的中文字符串 */
function collectExpressionStrings(expr: string, out: string[]): void {
  const wrapped = `(${expr})`
  const before = out.length
  collectTsStrings(wrapped, out)
  if (out.length > before) return
  // 表达式里出现 TSX 解析不了的语法时退回逐字面量扫描（仍只认含中文的引号串）
  for (const m of expr.matchAll(/(['"`])((?:\\.|(?!\1)[\s\S])*?)\1/g)) {
    if (hasCJK(m[2])) out.push(m[2])
  }
}

interface TemplateNode {
  type: number
  /** TEXT 是字符串；INTERPOLATION(type 5) 是 { content: string } 表达式节点 */
  content?: string | { content?: string }
  value?: { content?: string }
  exp?: { content?: string }
  props?: TemplateNode[]
  children?: TemplateNode[]
  branches?: TemplateNode[]
}

function walkTemplate(node: TemplateNode | undefined, out: string[]): void {
  if (!node) return
  switch (node.type) {
    case 2: // TEXT
      if (typeof node.content === 'string' && hasCJK(node.content)) out.push(node.content)
      break
    case 5: {
      // INTERPOLATION：`{{ ... }}` 里的 JS 表达式（如 {{ ok ? '通过' : '失败' }}）。
      // 曾整类漏扫 —— 插值里的中文既不进文本节点也不进 DIRECTIVE。
      const expr = typeof node.content === 'object' ? node.content?.content : undefined
      if (expr) collectExpressionStrings(expr, out)
      break
    }
    case 6: // ATTRIBUTE（静态值；`:foo` 是 DIRECTIVE）
      if (node.value?.content && hasCJK(node.value.content)) out.push(node.value.content)
      break
    case 7: // DIRECTIVE（v-if / v-for / :prop / 插槽绑定的表达式）
      if (node.exp?.content) collectExpressionStrings(node.exp.content, out)
      break
  }
  // ⚠️ 属性节点挂在 props 上，不是 children：漏掉这行，静态 label="名称"
  // 与 :title="'中文'" 全部扫不到（曾漏 298 条）。
  node.props?.forEach((child) => walkTemplate(child, out))
  node.children?.forEach((child) => walkTemplate(child, out))
  node.branches?.forEach((child) => walkTemplate(child, out))
}

/* ---------- 扫描 ---------- */

interface Finding {
  file: string
  count: number
  samples: string[]
}

function scanFile(absPath: string): string[] {
  const rel = relative(ROOT, absPath).split(sep).join('/')
  const out: string[] = []
  if (rel.startsWith('src/locales/')) return out

  if (absPath.endsWith('.vue')) {
    const source = readFileSync(absPath, 'utf8')
    const { descriptor } = parseSfc(source, { filename: absPath })
    for (const block of [descriptor.script, descriptor.scriptSetup]) {
      if (block?.content) collectTsStrings(block.content, out)
    }
    walkTemplate(descriptor.template?.ast as unknown as TemplateNode | undefined, out)
    return out
  }

  if (absPath.endsWith('.ts') || absPath.endsWith('.mts')) {
    collectTsStrings(readFileSync(absPath, 'utf8'), out)
  }
  return out
}

function walkDir(dir: string, files: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const abs = join(dir, entry)
    const st = statSync(abs)
    if (st.isDirectory()) walkDir(abs, files)
    else if (/\.(ts|vue|mts)$/.test(entry) && !entry.endsWith('.d.ts')) files.push(abs)
  }
  return files
}

const findings: Finding[] = []
/* allowlist：按文件 + **精确字符串** 豁免，只收「不是界面文案」的中文字面量
   （如旧手册 slug 别名表 —— 那些字符串是外部链接的历史锚点）。
   逐字列出而不是放宽整个文件，是为了让同一文件里新增的中文仍然变红；
   条目失效（被允许的字符串在文件里找不到了）也变红，防止豁免悄悄留下来。 */
type AllowEntry = { reason: string; values: string[] }
let allowlist: Record<string, AllowEntry> = {}
try {
  allowlist = JSON.parse(readFileSync(ALLOWLIST_PATH, 'utf8')) as Record<string, AllowEntry>
} catch {
  allowlist = {}
}
const allowRemaining = new Map<string, Set<string>>()
for (const [file, entry] of Object.entries(allowlist)) {
  allowRemaining.set(file, new Set(entry.values))
}

for (const abs of walkDir(SRC).sort()) {
  const file = relative(ROOT, abs).split(sep).join('/')
  const allowed = allowRemaining.get(file)
  const kept: string[] = []
  for (const s of scanFile(abs)) {
    if (allowed?.delete(s)) continue
    kept.push(s)
  }
  if (kept.length === 0) continue
  findings.push({
    file,
    count: kept.length,
    samples: [...new Set(kept)].slice(0, 5),
  })
}
const staleAllowed = [...allowRemaining.entries()]
  .flatMap(([file, left]) => [...left].map((v) => `${file}: ${v}`))

const current: Record<string, number> = {}
for (const f of findings) current[f.file] = f.count

if (LIST) {
  for (const f of findings.sort((a, b) => b.count - a.count)) {
    console.log(`${String(f.count).padStart(4)}  ${f.file}`)
    console.log(`      ${f.samples.join(' | ')}`)
  }
  process.exit(0)
}

let baseline: Record<string, number> = {}
let baselineExists = true
try {
  baseline = JSON.parse(readFileSync(BASELINE_PATH, 'utf8')) as Record<string, number>
} catch {
  baseline = {}
  baselineExists = false
}

if (UPDATE) {
  /* 首次建立基线（文件不存在）允许写全量；之后只允许下调：
     任何文件高于基线都拒绝，避免 `--update-baseline` 成为绕过守卫的后门。 */
  const increases = baselineExists
    ? Object.keys(current).filter((file) => current[file] > (baseline[file] ?? 0))
    : []
  if (increases.length > 0) {
    console.error('拒绝更新基线：以下文件的中文条数高于现有基线（先迁移，再下调）')
    for (const file of increases) {
      console.error(`  ${file}: ${baseline[file] ?? 0} → ${current[file]}`)
    }
    process.exit(1)
  }
  const next: Record<string, number> = {}
  for (const file of Object.keys(current).sort()) next[file] = current[file]
  writeFileSync(BASELINE_PATH, `${JSON.stringify(next, null, 2)}\n`, 'utf8')
  const lowered = Object.keys(baseline).length - Object.keys(next).length
  console.log(`基线已更新：${Object.keys(next).length} 个文件（移除 ${Math.max(0, lowered)} 个归零文件）`)
  const totalBefore = Object.values(baseline).reduce((a, b) => a + b, 0)
  const totalAfter = Object.values(next).reduce((a, b) => a + b, 0)
  console.log(`中文条数：${totalBefore} → ${totalAfter}`)
  process.exit(0)
}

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

const regressions = findings
  .filter((f) => f.count > (baseline[f.file] ?? 0))
  .sort((a, b) => b.count - a.count)

const total = findings.reduce((sum, f) => sum + f.count, 0)
const baseTotal = Object.values(baseline).reduce((sum, n) => sum + n, 0)
console.log(`\n== CJK 棘轮 ==\n当前 ${total} 条 / 基线 ${baseTotal} 条 / ${findings.length} 个文件`)

yes(
  regressions.length === 0,
  `没有文件超过基线（${regressions.length} 个超限）`,
  regressions
    .slice(0, 20)
    .map((f) => `${f.file}: 基线 ${baseline[f.file] ?? 0} → 当前 ${f.count}\n      例：${f.samples.join(' | ')}`)
    .join('\n    '),
)

const stale = Object.keys(baseline).filter((file) => (current[file] ?? 0) < baseline[file])
yes(
  stale.length === 0,
  `基线没有可下调的陈旧项（${stale.length} 个文件已低于基线，请跑 --update-baseline）`,
  stale.slice(0, 20).map((f) => `${f}: ${baseline[f]} → ${current[f] ?? 0}`).join('\n    '),
)

const allowValues = Object.values(allowlist).reduce((n, e) => n + e.values.length, 0)
yes(
  staleAllowed.length === 0,
  `allowlist ${Object.keys(allowlist).length} 个文件 / ${allowValues} 条豁免都还在用（${staleAllowed.length} 条失效）`,
  staleAllowed.slice(0, 20).join('\n    '),
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
