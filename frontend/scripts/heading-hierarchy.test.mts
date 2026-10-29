/**
 * 标题层级守卫（2026-10-28 audit P2）
 *
 * 缺陷：全站 `<h3>` 数量为 0，却有 2 个 `<h4>`（LogDetailDrawer 的
 * 「基本信息」「上游快照」）。屏幕阅读器的标题导航会从 h1 直接跳到 h4，
 * 中间两级不存在 —— 用户按标题浏览时这两个区块"凭空出现"。
 * 根因是"想要这个字号所以用这个标签"，把 heading 当样式用了。
 *
 * 本文件钉两件事：
 *   ① .vue 模板里出现的 heading 标签必须构成连续层级（不跳级）；
 *   ② 不许用 heading 标签当样式载体（那两处改成了 h2，样式由 .ld-section h2 管）。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'dist') continue
    const full = `${dir}/${name}`
    if (statSync(full).isDirectory()) walk(full, out)
    else if (name.endsWith('.vue')) out.push(full)
  }
  return out
}

const files = walk(`${root}src`)

/**
 * 取一份 .vue 的"模板部分"。
 *
 * ⚠️ 不能用 `<template[^>]*>([\s\S]*?)<\/template>` 非贪婪切：文件里
 * 普遍有嵌套 `<template v-if>` / `<template v-else>`（LogDetailDrawer 有 4 个
 * `<template>`），非贪婪会停在第一个 `</template>`，把后面的真标题全漏掉 ——
 * 第一版守卫就这么假绿过（"没有 h3-h6"通过，其实那段代码压根没被扫）。
 *
 * 改为**减法**：剥掉 `<script>` / `<style>` 两个块，剩下的全是模板文本。
 * 这同时解决了另一类误报：注释和字符串字面量里会提到 `<h3>`、`<h4>`
 * （SnippetMenu.vue 就有给用户的代码示例 `<h1>Hello</h1>`），那些不是真标题。
 */
function templateOf(src: string): string {
  return src
    .replace(/<script[^>]*>[\s\S]*?<\/script>/g, '')
    .replace(/<style[^>]*>[\s\S]*?<\/style>/g, '')
}

console.log(`\n== 1) ${files.length} 个 .vue 里 heading 标签不跳级 ==`)
{
  /* 判据：每个文件模板中出现的 heading 标签集合，按层级排序后不许跳过一级。
     ⚠️ 判据是"出现的层级集合"，不是"出现次数" —— 一个文件同时有 h1 和 h3
     而没有 h2 才是缺陷；只有 h2 是正常的（子区块标题）。
     ⚠️ 必须只看 <template> 里的标签：<script> 里可能有 `<h1>Hello</h1>`
     这类**字符串字面量**（SnippetMenu.vue 就有，是给用户的代码示例），
     那不是真标题。第一版全文 grep 会把它算进去。 */
  const bad: string[] = []
  for (const f of files) {
    const s = readFileSync(f, 'utf8')
    const tpl = templateOf(s)
    const levels = [...new Set(
      [...tpl.matchAll(/<h([1-6])[\s>]/g)].map((m) => Number(m[1]))
    )].sort((a, b) => a - b)
    for (let i = 1; i < levels.length; i++) {
      if (levels[i] - levels[i - 1] > 1) {
        bad.push(`${f.replace(root, '')}: h${levels[i - 1]} → h${levels[i]} 跳级`)
      }
    }
  }
  yes(bad.length === 0,
     bad.length === 0 ? '所有文件内标题层级连续（无跳级）' : `有 ${bad.length} 处跳级：${bad.join('；')}`)

  /* 判据 B（2026-10-28 对抗审计补）：判据 A 是**文件内相对关系**，对"单层级文件"
     天然空放行 —— 一个文件只有 <h2> 时集合 {2} 连续，恒真。
     实测确实有两页这样：/settings 与 /projects/:id 的页标题是 <h2>，
     而全站其余 8 页都是 <h1> 起。屏幕阅读器用户按标题浏览这两页时，
     一进页面就落在二级 —— 正是本次要修的同一类问题，只是换了方向。
     口径：页面级组件的最高 heading 必须是 h1；
     例外是抽屉/对话框（teleport 到 body 的独立 landmark，从 h2 起算），列白名单。 */
  const LANDMARK_OK = [
    'components/workbench/LogDetailDrawer.vue',
    'components/workbench/ManualDrawer.vue',
    'components/workbench/AiAssistDrawer.vue',
  ]
  const wrongTop: string[] = []
  for (const f of files) {
    const rel = f.replace(root, '')
    if (LANDMARK_OK.some((ok) => rel.endsWith(ok))) continue
    const levels = [...new Set(
      [...templateOf(readFileSync(f, 'utf8')).matchAll(/<h([1-6])[\s>]/g)].map((m) => Number(m[1]))
    )].sort((a, b) => a - b)
    if (levels.length > 0 && levels[0] !== 1) {
      wrongTop.push(`${rel} 最高层级是 h${levels[0]}`)
    }
  }
  yes(wrongTop.length === 0,
     wrongTop.length === 0
       ? '所有页面级组件的最高 heading 是 h1（无"从 h2 起算"的页面）'
       : `有 ${wrongTop.length} 个组件标题不起于 h1：${wrongTop.join('；')}`)
  /* 判据 C（H14 补）：判据 B 在"一个 heading 都没有"时会跳过 —— 而把页标题
     从 <h1> 换成 <div class="mp-title"> 正是那种改法：层级不再跳级了（因为没有
     层级了），可屏幕阅读器的大纲彻底空了。接入 .mp-page 骨架的页面必须有一个
     <h1 class="mp-title">。 */
  const noH1: string[] = []
  for (const f of files) {
    const rel = f.replace(root, '')
    if (LANDMARK_OK.some((ok) => rel.endsWith(ok))) continue
    const s = readFileSync(f, 'utf8')
    /* 只查接入骨架的页面（有 .mp-page-head 或 .mp-page），其余组件本就不该有页标题 */
    if (!/class="[^"]*\bmp-page\b/.test(s)) continue
    if (!/<h1[^>]*class="[^"]*\bmp-title\b/.test(templateOf(s))) {
      noH1.push(rel)
    }
  }
  yes(noH1.length === 0,
     noH1.length === 0
       ? '接入 .mp-page 的页面都有 <h1 class="mp-title">（页标题没被换成 div）'
       : `有 ${noH1.length} 个页面缺 h1 页标题：${noH1.join('；')}`)
}

console.log('\n== 2) LogDetailDrawer 用 h2（抽屉是独立 landmark）==')
{
  const s = readFileSync(`${root}src/components/workbench/LogDetailDrawer.vue`, 'utf8')
  /* ⚠️ 只看模板文本（见 templateOf 的注释）：全文扫会把 style 注释里的
     `<h3>`、script 里的示例代码当成真标签。第一版两处都栽过：
     全文扫 → 报了不存在的缺陷；改用非贪婪切模板 → 漏扫后段、假绿。 */
  const tpl = templateOf(s)
  /* 抽屉 teleport 到 body、EP 给它 role=dialog + aria-label，是独立 landmark，
     内部标题从 h2 起算与页面 h1 连续。改回 h4 会重新跳级。
     2026-10-30：文案已 i18n 化（6131d50，logs.basicInfo / logs.upstream），
     识别改挂 i18n 键（原中文字面断言随 i18n 化腐化成假红）。 */
  yes(/<h2>\{\{\s*t\('logs\.basicInfo'\)\s*\}\}<\/h2>/.test(tpl), '「基本信息」是 h2（logs.basicInfo）')
  yes(/<h2>\{\{\s*t\('logs\.upstream'\)\s*\}\}<\/h2>/.test(tpl), '「上游快照」是 h2（logs.upstream）')
  yes(!/<h[3-6][\s>]/.test(tpl), '抽屉内没有 h3-h6（不引入新的跳级）')
  /* 样式必须跟着走：标签换了选择器没换 = 静默丢失样式 */
  yes(/\.ld-section h2\s*\{/.test(s), '样式选择器是 .ld-section h2（与标签同步）')
  const body = /\.ld-section h2\s*\{([^}]*)\}/.exec(s)?.[1] ?? ''
  yes(/font-size:\s*13px/.test(body), '.ld-section h2 字号仍是 13px（换标签不该改变视觉）')
  yes(/font-weight:\s*600/.test(body), '.ld-section h2 字重仍是 600')
  yes(/color:\s*var\(--mp-color-text-primary\)/.test(body),
     '.ld-section h2 颜色仍是 --mp-color-text-primary（与改前 rgb(15,23,42) 同值）')
}

console.log('\n== 3) 页面标题统一 h1（五页骨架）==')
{
  /* page-style.test.mts 已钉 .mp-page 接入，这里补一条标题层级：
     接入骨架的页面，页标题必须是 h1，否则与未接入的页混在一起时层级会乱。 */
  for (const f of ['ProjectVarsView', 'AuditLogsView', 'LogStatsView', 'LogListView',
                   'AssetLibraryView', 'UserManagementView', 'ProjectListView']) {
    const s = readFileSync(`${root}src/views/${f}.vue`, 'utf8')
    yes(/<h1 class="mp-title">/.test(s), `${f}.vue 页标题是 <h1 class="mp-title">`)
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
