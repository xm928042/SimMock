/**
 * 04 图标系统守卫。
 *
 * 真源：
 * - src/components/icons/paths.ts（几何）
 * - src/components/icons/index.ts（EP 兼容导出 → 04 name）
 * - src/components/icons/SIcon.vue（唯一渲染器）
 *
 * 判据：
 * ① 12 个核心语义齐全，注册表规模够用（防止有人把表删空后全绿）
 * ② 几何只用 currentColor，不允许 hex/rgb/hsl（深色浅色共用一套资产）
 * ③ 几何坐标不越出 24 网格（矩形/圆/椭圆/线逐项算包围盒；路径数字限制 ±24）
 * ④ 兼容层每个 make('name') 都能在几何表里找到；不能有悬空 name
 * ⑤ src 下不再直接依赖 @element-plus/icons-vue
 * ⑥ 侧栏每个 nav-item 都有图标；品牌标记在壳层与登录页都走 BrandMark
 * ⑦ SIcon 的规格钉住：24 viewBox / 1.6 stroke / 18% fill / currentColor / aria-hidden
 * ⑧ 所有 el-button 必须带图标（:icon / prefix-icon / el-icon / SIcon / svg）
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/icon-system.test.mts
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join, relative } from 'node:path'
import { ICON_PATHS } from '../src/components/icons/paths.ts'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
const read = (...p: string[]) => readFileSync(join(root, ...p), 'utf8')

let fails = 0
let checks = 0
function ok(cond: boolean, label: string) {
  checks++
  if (!cond) {
    fails++
    console.error(`✗ ${label}`)
  }
}

function walk(dir: string, ext: string, out: string[] = []): string[] {
  for (const f of readdirSync(dir)) {
    const p = join(dir, f)
    if (statSync(p).isDirectory()) walk(p, ext, out)
    else if (f.endsWith(ext)) out.push(p)
  }
  return out
}

const names = Object.keys(ICON_PATHS) as Array<keyof typeof ICON_PATHS>

// ---------------------------------------------------------------------------
// ① 核心语义与规模
// ---------------------------------------------------------------------------
const CORE = [
  'project', 'api', 'bank', 'run', 'logs', 'stats',
  'assets', 'search', 'ai', 'settings', 'audit', 'user',
] as const
for (const name of CORE) {
  ok(name in ICON_PATHS, `① 核心语义 ${name} 必须在几何表里（导航/空状态共用）`)
}
ok(names.length >= 60, `① 几何表至少 60 个图标（实得 ${names.length}；删表不能全绿）`)

// ---------------------------------------------------------------------------
// ② 只用 currentColor
// ---------------------------------------------------------------------------
for (const name of names) {
  const svg = String(ICON_PATHS[name])
  ok(!/#[0-9a-fA-F]{3,8}\b/.test(svg), `② ${name}: 不允许 hex 颜色（只能 currentColor）`)
  ok(!/\brgba?\s*\(/i.test(svg), `② ${name}: 不允许 rgb/rgba 颜色`)
  ok(!/\bhsla?\s*\(/i.test(svg), `② ${name}: 不允许 hsl/hsla 颜色`)
  // 命名色（fill="red"）不走上面三条，必须逐个属性值白名单：只许 currentColor / none。
  // fill-opacity / stroke-width 后面跟的是 `-`，不会被 `(fill|stroke)="` 误配。
  for (const am of svg.matchAll(/(fill|stroke)\s*=\s*"([^"]*)"/g)) {
    ok(
      am[2] === 'currentColor' || am[2] === 'none',
      `② ${name}: ${am[1]}="${am[2]}" 只允许 currentColor / none（命名色/固定色会破坏深浅主题）`,
    )
  }
  ok(!/\bstyle\s*=/.test(svg), `② ${name}: 不允许 style 内联（可绕开颜色白名单）`)
}

// ---------------------------------------------------------------------------
// ③ 24 网格边界
// ---------------------------------------------------------------------------
const NUM = /-?\d*\.?\d+/g
function numsOf(src: string): number[] {
  return (src.match(NUM) ?? []).map(Number)
}
function attr(tag: string, name: string): number[] {
  // 前面必须是空白，避免 `x` 命中 `rx`、`y` 命中 `ry`。
  const m = tag.match(new RegExp(`(?:^|\\s)${name}="([^"]*)"`))
  return m ? numsOf(m[1]) : []
}
const TAG_RE = /<(rect|circle|ellipse|line)\b[^>]*>/g
for (const name of names) {
  const svg = String(ICON_PATHS[name])

  for (const dm of svg.matchAll(/d="([^"]*)"/g)) {
    for (const n of numsOf(dm[1])) {
      ok(Math.abs(n) <= 24, `③ ${name}: 路径坐标 ${n} 越出 ±24 网格`)
    }
  }
  const geomCount = (svg.match(/<(rect|circle|ellipse|line|path)\b/g) ?? []).length
  ok(geomCount > 0, `③ ${name}: 没有任何图形（空图标会渲染成空白）`)

  for (const tm of svg.matchAll(TAG_RE)) {
    const tag = tm[0]
    const kind = tm[1]
    if (kind === 'rect') {
      const [x, y, w, h] = ['x', 'y', 'width', 'height'].map((a) => attr(tag, a)[0] ?? 0)
      ok(x >= 0 && y >= 0 && x + w <= 24 && y + h <= 24, `③ ${name}: rect(${x},${y},${w},${h}) 越出 24 网格`)
    } else if (kind === 'circle') {
      const cx = attr(tag, 'cx')[0] ?? 0
      const cy = attr(tag, 'cy')[0] ?? 0
      const r = attr(tag, 'r')[0] ?? 0
      ok(cx - r >= 0 && cy - r >= 0 && cx + r <= 24 && cy + r <= 24, `③ ${name}: circle(${cx},${cy},r${r}) 越出 24 网格`)
    } else if (kind === 'ellipse') {
      const cx = attr(tag, 'cx')[0] ?? 0
      const cy = attr(tag, 'cy')[0] ?? 0
      const rx = attr(tag, 'rx')[0] ?? 0
      const ry = attr(tag, 'ry')[0] ?? 0
      ok(cx - rx >= 0 && cy - ry >= 0 && cx + rx <= 24 && cy + ry <= 24, `③ ${name}: ellipse 越出 24 网格`)
    } else {
      const [x1, y1, x2, y2] = ['x1', 'y1', 'x2', 'y2'].map((a) => attr(tag, a)[0] ?? 0)
      ok([x1, y1, x2, y2].every((v) => v >= 0 && v <= 24), `③ ${name}: line 越出 24 网格`)
    }
  }
}

// ---------------------------------------------------------------------------
// ④ 兼容层没有悬空 name
// ---------------------------------------------------------------------------
const compat = read('src', 'components', 'icons', 'index.ts')
const made = [...compat.matchAll(/make\('([^']+)'\)/g)].map((m) => m[1])
ok(made.length >= 60, `④ 兼容层至少导出 60 个（实得 ${made.length}）`)
for (const name of made) {
  ok(name in ICON_PATHS, `④ 兼容层 make('${name}') 在几何表里不存在（渲染会得到 undefined）`)
}
const exported = [...compat.matchAll(/export\s+const\s+([A-Z][\w]*)\s*=\s*make/g)].map((m) => m[1])
ok(new Set(exported).size === exported.length, '④ 兼容层导出名不能重复')

// ---------------------------------------------------------------------------
// ⑤ 不再直接依赖 Element Plus 图标包
// ---------------------------------------------------------------------------
const vues = walk(join(root, 'src'), '.vue')
for (const file of vues) {
  const rel = relative(root, file)
  const src = readFileSync(file, 'utf8')
  ok(!/from\s+['"]@element-plus\/icons-vue['"]/.test(src), `⑤ ${rel}: 仍直接导入 @element-plus/icons-vue`)
}

// ---------------------------------------------------------------------------
// ⑥ 侧栏导航图标 + 品牌标记
// ---------------------------------------------------------------------------
const shell = read('src', 'components', 'AppShell.vue')
const navItems = [...shell.matchAll(/<router-link[^>]*class="nav-item"[\s\S]*?<\/router-link>/g)]
  .concat([...shell.matchAll(/<button[^>]*class="nav-item[^"]*"[\s\S]*?<\/button>/g)])
ok(navItems.length >= 10, `⑥ 前置：AppShell 里至少识别到 10 个 nav-item（实得 ${navItems.length}）`)
for (const [i, block] of navItems.entries()) {
  ok(/<el-icon>\s*<[A-Z]/.test(block[0]), `⑥ 侧栏第 ${i + 1} 个 nav-item 没有图标`)
}
ok(/<BrandMark\b/.test(shell), '⑥ AppShell 品牌位必须使用 BrandMark（04 标记）')
ok(!/<text\b[^>]*>SimMock<\/text>/.test(shell), '⑥ 品牌标记内不允许塞文字（16px 下必糊）')
const login = read('src', 'views', 'LoginView.vue')
ok(/<BrandMark\b/.test(login), '⑥ 登录页品牌位必须使用 BrandMark（04 标记）')
for (const asset of ['logo.svg', 'favicon.svg']) {
  const p = join(root, 'public', asset)
  ok(existsSync(p), `⑥ 前置：public/${asset} 存在`)
  if (existsSync(p)) {
    const svg = readFileSync(p, 'utf8')
    ok(/M30 66V34l18 13 18-13v32/.test(svg), `⑥ public/${asset} 必须是 04 的 M 形（不是旧版文字 logo）`)
  }
}

// ---------------------------------------------------------------------------
// ⑦ SIcon 规格
// ---------------------------------------------------------------------------
const icon = read('src', 'components', 'icons', 'SIcon.vue')
ok(/viewBox="0 0 24 24"/.test(icon), '⑦ SIcon 必须是 24×24 viewBox')
ok(/stroke-width="1\.6"/.test(icon), '⑦ SIcon 必须是 1.6px 线稿')
ok(/fill-opacity="\.18"/.test(icon), '⑦ SIcon 必须是 18% 同色填充')
ok(/fill="currentColor"/.test(icon) && /stroke="currentColor"/.test(icon), '⑦ SIcon 必须只用 currentColor')
ok(/aria-hidden="true"/.test(icon), '⑦ SIcon 默认对读屏隐藏（装饰图标）')
ok(/v-html="inner"/.test(icon), '⑦ SIcon 必须从几何表渲染（不能自己再写一份图形）')

// ---------------------------------------------------------------------------
// ⑧ 所有 el-button 必须带图标（04 图标系统全覆盖）
// ---------------------------------------------------------------------------
/** 引号感知地扫开标签：属性值里的 `>` 不会截断标签。 */
function findOpenTags(src: string, tag: string): Array<{ start: number; end: number; attrs: string }> {
  const out: Array<{ start: number; end: number; attrs: string }> = []
  const re = new RegExp('<' + tag + '\\b', 'g')
  let m: RegExpExecArray | null
  while ((m = re.exec(src))) {
    let i = re.lastIndex
    let quote = ''
    while (i < src.length) {
      const c = src[i]
      if (quote) {
        if (c === quote) quote = ''
      } else if (c === '"' || c === "'") {
        quote = c
      } else if (c === '>') {
        out.push({ start: m.index, end: i + 1, attrs: src.slice(re.lastIndex, i) })
        re.lastIndex = i + 1
        break
      }
      i++
    }
  }
  return out
}
/** 取开标签到闭合标签之间的内容；自闭合标签返回空串。 */
function bodyOf(src: string, openEnd: number, tag: string): string {
  const before = src.slice(0, openEnd)
  if (/\/\s*>$/.test(before)) return ''
  let depth = 1
  const re = new RegExp('<' + tag + '\\b|</' + tag + '>', 'g')
  re.lastIndex = openEnd
  let m: RegExpExecArray | null
  while ((m = re.exec(src))) {
    if (m[0].startsWith('</')) {
      depth--
      if (depth === 0) return src.slice(openEnd, m.index)
    } else {
      const close = src.indexOf('>', m.index)
      if (close !== -1 && !/\/\s*>$/.test(src.slice(m.index, close + 1))) depth++
    }
  }
  return src.slice(openEnd, openEnd + 300)
}
const iconless: string[] = []
let buttonCount = 0
for (const file of vues) {
  const rel = relative(root, file)
  const src = readFileSync(file, 'utf8').replace(/<!--[\s\S]*?-->/g, '')
  for (const tag of findOpenTags(src, 'el-button')) {
    buttonCount++
    const body = bodyOf(src, tag.end, 'el-button')
    const hasIcon =
      /:icon\s*=|prefix-icon\s*=|suffix-icon\s*=/.test(tag.attrs) ||
      /<(el-icon|SIcon|svg|img)\b/.test(body)
    if (!hasIcon) iconless.push(`${rel}:${src.slice(0, tag.start).split('\n').length}`)
  }
}
/* 2026-11-10（统一 AI 助手入口 Task 12）：旧 AI 面板三个文件（AiAssistDrawer /
 * AiPanelShell / AiSourceSelect）随入口下线删除，按本守卫口径共少 9 个
 * el-button（BASE 39bf24bc 实测全仓 280 → 现 271）。这是真实的 UI 下线，
 * 不是扫描失效；下限按实测重设并写明来源。iconless 判据一行未动。
 * 2026-11-13（5b71472f 项目设置成员操作列图标化）：该页 7 个文字按钮改为
 * .mp-op 图标按钮，全仓 el-button 276 → 269（BASE eeaec365 实测 276；
 * 5b71472f 单文件 -7）。同为真实 UI 变化，不是扫描失效；下限按实测重设。 */
ok(buttonCount >= 269, `⑧ 前置：至少扫到 269 个 el-button（实得 ${buttonCount}；扫描失效不能全绿）`)
ok(iconless.length === 0, `⑧ 所有 el-button 必须带图标，缺图标：${iconless.join('、')}`)

// ---------------------------------------------------------------------------
if (fails) {
  console.error(`\n✗ icon-system: ${fails}/${checks} 条断言失败`)
  process.exit(1)
}
console.log(`✓ icon-system: ${checks} 条断言全过（${names.length} 个图标）`)
