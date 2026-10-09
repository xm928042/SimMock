/**
 * 列表页页头 / 筛选行样式抽到全局 theme.css（2026-10-10）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/page-style.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ================================ 断言清单（5 组）================================
 *   1) theme.css 里有 `.page-header` / `.page-title` / `.page-subtitle` /
 *      `.page-filters` / `.page-filter-input`，且是**全局**样式（无 `:deep()`）、
 *      且 `main.ts` 真的 import 了它
 *   2) ProjectListView / AuditLogsView 不再自带这三段的定义，但模板里的
 *      `class="page-header"` 等**用法仍在**；同文件 `.surface` / `.toolbar`
 *      等其它样式一个都没被误删
 *   3) `.page-filters` 的栅格规格逐字钉死（含那串 min(200px, 100%)）
 *   4) ★ 抽到全局的值与 **git HEAD 里两个旧页面的副本逐字一致**
 *   5) 负向守卫：全仓其它 `.vue` 也没人自带这套定义（防止第三份副本重新长出来）
 *
 * ⚠️ 本文件与 `asset-library-edit.test.mts` 同一性质：**源码形状断言，只管字符串
 *   不管运行时**。仓库没有 vitest / jsdom 也没有 SFC 编译链，`.vue` 在 node 里
 *   import 不了。它成立的原因是这次改动的产物全是**纯 CSS 文本**——CSS 的渲染结果
 *   只由「选择器 + 声明」决定，把两段文本比对到逐字相同，就等于比对到逐像素相同。
 *   真正管运行时兜底的是 `npm run vue-tsc`（模板类型）与浏览器实测。
 *
 * ⚠️ 第 4 组的基线取自 git 历史，而不是把期望值硬写在本文件里。这是刻意的：
 *   基线的唯一价值是「旧页面当时**真实**长什么样」，写死一份就退化成了自己断言
 *   自己。代价是本文件依赖 git（本仓测试都在仓库内跑，成立）；为防止本轮改动
 *   提交后基线消失，`baseline()` 会退到 `git log -S` 找到的「删掉它们的那次提交」
 *   的父提交，并把实际用的是哪个 ref 打印出来 —— 换基线时不会是无声无息的。
 * ===========================================================================
 */
import { readFileSync, readdirSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

let fails = 0
let pass = 0

function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else {
    pass++
    console.log(`✓ ${label}`)
  }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const ROOT = fileURLToPath(new URL('../../', import.meta.url))
const read = (rel: string): string => readFileSync(new URL(`../${rel}`, import.meta.url), 'utf8')

const theme = read('src/styles/theme.css')
const main = read('src/main.ts')

/** 剥掉 CSS 与 HTML 注释。⚠️ 不处理 `//`（CSS 行注释本仓不用），
 *  所以对 URL 里的 `//` 无副作用；但**不能**拿它去剥 TS 行注释（见 stripTsComments）。 */
const stripComments = (s: string): string =>
  s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/<!--[\s\S]*?-->/g, '')
/** 空白归一化（折叠成单空格）—— 只为「同一段 CSS 的排版差异不算差异」。 */
const norm = (s: string): string => s.replace(/\s+/g, ' ').trim()

/**
 * 把一段 CSS 切成「选择器列表 → 声明」的所有规则。
 *
 * ⚠️ 解析前**必须剥注释**：`/* … *\/` 里没有花括号，所以 `[^{}]+` 会把整段注释
 * 一起吞进「选择器」那半截 → `.page-header` 前面只要跟着一段注释就再也匹配不上。
 * 这个坑实跑过一次：theme.css 的 `.page-header` 与 `.page-filters` 恰好都紧跟在
 * 注释块后面，于是它们静默「解析失败」，而紧跟规则体的 `.page-title` 正常。
 * 更糟的是解析失败时 ruleOf 返回 null，而 null === null 是绿的 —— 下面 group 4 的
 * 「规则可解析」两条守卫就是专门挡这个假绿的，去掉它们整组第 4 组会变成自证。
 */
function* rulesOf(css: string): Generator<{ sels: string[]; body: string }> {
  for (const m of stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const sels = m[1].split(',').map((s) => s.trim()).filter(Boolean)
    if (sels.length) yield { sels, body: norm(m[2]) }
  }
}
/**
 * 找出「选择器列表中含 sel」的那一条规则，压成 `选择器 { 声明 }`；找不到返回 null。
 * 选择器列表整体参与比对 —— 否则有人写 `.foo, .page-header {`（给页面标题也套上
 * 栅格）时，下面那些「只断 .page-header 的声明」的判据照样绿。
 */
function ruleOf(css: string, sel: string): string | null {
  for (const r of rulesOf(css)) {
    if (r.sels.includes(sel)) return `${r.sels.join(', ')} { ${r.body} }`
  }
  return null
}
/** 某选择器出现在**几条**规则里。必须钉死为 1 —— 见 group 1 的「唯一性」注释。 */
function ruleCount(css: string, sel: string): number {
  let n = 0
  for (const r of rulesOf(css)) if (r.sels.includes(sel)) n++
  return n
}
/** 从一条规则里取某个属性的值（保留 !important）。取不到返回 ''。 */
function propOf(rule: string | null, prop: string): string {
  const m = new RegExp(`(?:^|[;{\\s])${prop}\\s*:\\s*([^;]*)`).exec(rule ?? '')
  return norm(m?.[1] ?? '')
}
/** 定义式（`.page-title {`）判据。`class="page-title"` 这种用法式不匹配。 */
const defines = (css: string, cls: string): boolean =>
  new RegExp(`\\.${cls}\\s*[,{]`).test(stripComments(css))

/** 取一个 `.vue` 里全部 `<style>` 段的内容（可能有多段，拼在一起）。
 *  ⚠️ 解析 CSS 规则**只能喂这一段**：整份 SFC 拿去跑 `ruleOf`，`<style scoped>`
 *  这个标签名会被算进「选择器」那半截（`</script>\n\n<style scoped>\n.page-header`
 * 整体才等于一个选择器），于是紧跟在 `<style>` 开标签后的第一条规则必然解析失败。
 *  同一个坑首轮踩了两次：theme.css 那边是注释块、.vue 这边是 `<style scoped>`。 */
function styleOf(vue: string): string {
  const out: string[] = []
  for (const m of vue.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) out.push(m[1])
  return out.join('\n')
}
/** 剥 TS 的注释（行注释 + 块注释）。⚠️ 只用于 main.ts 那条 import 判据。 */
const stripTsComments = (s: string): string =>
  s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^[ \t]*\/\/.*$/gm, '')

const VIEW_DIR = 'frontend/src/views'
const PAGES = ['ProjectListView.vue', 'AuditLogsView.vue']
const HEADER_CLASSES = ['page-header', 'page-title', 'page-subtitle']

/* ===========================================================================
 * 0) 前提：文件都读得到
 * ========================================================================= */
console.log('\n== 0) 前提 ==')
{
  yes(theme.includes('.page-header'), 'theme.css 读得到')
  yes(PAGES.every((f) => read(`src/views/${f}`).length > 0), '两个旧页面都读得到')
}

/* ===========================================================================
 * 1) theme.css 里有那五个选择器，而且是**全局**样式
 * ========================================================================= */
console.log('\n== 1) 抽到全局的五个选择器 ==')
{
  for (const cls of ['page-header', 'page-title', 'page-subtitle', 'page-filters', 'page-filter-input']) {
    yes(defines(theme, cls), `theme.css 里定义了 .${cls}`)
  }

  // 缺陷：`.vue` 的 `<style scoped>` 会被编译成 `.page-header[data-v-xxx]`，
  // 写在 theme.css 里**没有** data 属性，于是命中不了。所以它必须是全局样式 ——
  // 这条由 main.ts 的 import 兜底，漏了就整轮静默失效（页面退回无样式），
  // 而 vue-tsc 对纯 CSS 完全不敏感，只有这里能断。
  // ⚠️ 必须扫**剥掉行注释后**的 main.ts：复审实测 `// import './styles/theme.css'`
  //   这条变异 ESCAPED 过 —— 把 import 注释掉等于整轮失效，而判据照样绿
  //   （import 那串字符还在，只是成了注释）。
  yes(/import\s+['"]\.\/styles\/theme\.css['"]/.test(stripTsComments(main)),
     '★main.ts 全局 import 了 theme.css（漏了就是整轮静默失效）')

  // 缺陷：非 scoped 的普通 .css 里 `:deep()` 不会被编译（那是 vue SFC 编译器的
  // 功能，PostCSS/Vite 处理 .css 时不认），写出来是一条无效选择器，被直接丢弃。
  // 症状是「控件内框怎么都没对齐」，且源码里明明写了那条规则。
  // ⚠️ 判据必须扫**剥掉注释后的** theme.css：这条规则上方那段注释里就写着
  // 「:deep() 无效」，全文匹配会把自己写的提醒判成违规。
  yes(!/:deep\(/.test(stripComments(theme)), '★theme.css 里没有 :deep()（非 scoped 样式里它不生效）')
  // 反面对照：内框统一必须走**裸后代选择器**，而且 input / select 共用同一条规则 ——
  // 分成两条各写一遍，几何值迟早会漂（当初外框对齐、框内参差就是这么来的）。
  // 断的是整条选择器列表：`{` 之前只允许是这两个类名，`:deep(` 藏不进去。
  eq((ruleOf(theme, '.page-filter-input .el-input__wrapper') ?? '').split(' {')[0],
     '.page-filter-input .el-input__wrapper, .page-filter-input .el-select__wrapper',
     '★内框统一走裸后代选择器，且 input/select 共用同一条规则')

  // ── 唯一性 ────────────────────────────────────────────────────────────────
  // 缺陷（复审实测 ESCAPED）：在本批规则**后面**再追一条同名规则，
  // `ruleOf`/`propOf` 只认第一条，于是下面所有判据全绿，而浏览器按层叠取的是
  // 后面那条 —— 排版已经被改掉了，没有任何一条断言会响。
  // 「一份样式只写一遍」不只是洁癖：重抄副本正是本轮要根治的缺陷。
  for (const cls of ['page-header', 'page-title', 'page-subtitle', 'page-filters', 'page-filter-input']) {
    eq(ruleCount(theme, `.${cls}`), 1, `（唯一性）.${cls} 在 theme.css 里只定义一次`)
  }
  eq(ruleCount(theme, '.page-filters .el-form-item'), 1, '（唯一性）.page-filters .el-form-item 只定义一次')
  eq(ruleCount(theme, '.page-filter-input .el-input__wrapper'), 1, '（唯一性）input 内框规则只出现一次')
  eq(ruleCount(theme, '.page-filter-input .el-select__wrapper'), 1, '（唯一性）select 内框规则只出现一次')
}

/* ===========================================================================
 * 2) 两个旧页面不再自带定义，但用法仍在，别的样式没被误删
 * ========================================================================= */
console.log('\n== 2) 两个旧页面的本地副本已删除 ==')
{
  for (const f of PAGES) {
    const view = stripComments(read(`src/views/${f}`))
    const styleAt = view.indexOf('<style')
    yes(styleAt > -1, `${f}：（前提）仍定位得到 <style> 段`)
    const style = view.slice(styleAt)
    yes(style.length > 0, `${f}：（前提）style 段没被整段删空`)

    for (const cls of HEADER_CLASSES) {
      // ⚠️ 判据只认**定义式**（`.page-title {` / `.page-title,`）。写成
      //   `class="page-title"` 的用法不该被判红 —— 那是模板里仍在用这套样式，
      //   正是本轮要保留的东西。
      yes(!defines(view, cls), `★${f}：不再自带 .${cls} 的定义`)
      // 反面对照：删除的是定义，不是用法。全局样式要真能生效，模板里的 class
      // 就必须还在；少了 class 会静默变成「完全没样式的裸标题」。
      yes(view.includes(`class="${cls}"`), `${f}：模板里 class="${cls}" 的用法仍在`)
    }

    // 本轮只准删那三段。同文件的其它页面专属样式若被顺手带走，
    // 编译不会报错、页面只是「表格没了边框」—— 所以逐个钉住。
    yes(defines(style, 'surface'), `${f}：（回归）页面专属的 .surface 还在`)
    yes(defines(style, 'toolbar'), `${f}：（回归）页面专属的 .toolbar 还在`)
  }
}

/* ===========================================================================
 * 3) `.page-filters` 栅格规格逐字钉
 * ========================================================================= */
console.log('\n== 3) 筛选行栅格规格 ==')
{
  const filters = ruleOf(theme, '.page-filters')
  yes(filters !== null, '（前提）定位得到 .page-filters 规则')

  // 缺陷：flex + flex-wrap 给按钮组留不出确定的宽度基准，窄屏下按钮会掉到
  // 任意位置（LogListView 为此迭代过两轮）。auto-fit 栅格是那两轮的结论，
  // 换成 flex 等于把踩过的坑重踩一遍，所以这一串整串钉死、不拆成碎片判据。
  eq(propOf(filters, 'grid-template-columns'),
     'repeat(auto-fit, minmax(min(200px, 100%), 1fr))',
     '★列宽是 repeat(auto-fit, minmax(min(200px, 100%), 1fr))')
  eq(propOf(filters, 'display'), 'grid', '筛选行是 grid（不是 flex-wrap）')
  eq(propOf(filters, 'column-gap'), '16px', '列距 16px')
  eq(propOf(filters, 'row-gap'), '4px', '行距 4px')
  eq(propOf(filters, 'align-items'), 'center', '栅格项垂直居中')

  // 缺陷：EP 的 .el-form-item 默认带 margin-bottom（inline 表单里是 20px），
  // 与 row-gap 叠加会把列挤窄 —— 原来就是靠这条清零的。
  const item = ruleOf(theme, '.page-filters .el-form-item')
  eq(propOf(item, 'margin-bottom'), '0', '（回归）form-item 的下外边距清零')
  eq(propOf(item, 'margin-right'), '0', '（回归）form-item 的右外边距清零')

  // label 固定宽度时输入框要吃掉列内剩余宽度，否则列宽变化时框不跟着伸缩
  eq(propOf(ruleOf(theme, '.page-filter-input'), 'width'), '100% !important',
     '输入控件吃满列宽')

  // 缺陷：EP 默认 el-input(1px 11px) / el-select(4px 12px) 各不相同，外框对齐
  // 但框内文字起始差 1~4px，同行扫过去明显参差。三条几何一起钉，缺一条就复发。
  const wrap = ruleOf(theme, '.page-filter-input .el-input__wrapper')
  eq(propOf(wrap, 'padding'), '1px 11px', '内框 padding 与 el-input 一致')
  eq(propOf(wrap, 'min-height'), '32px', '内框 min-height 钉死 32px')
  eq(propOf(wrap, 'box-sizing'), 'border-box', '内框 box-sizing 钉死（否则高度会多出边框）')
  // select 共用同一条声明 —— 分开写就会两边漂（这正是当初参差的成因）
  eq(ruleOf(theme, '.page-filter-input .el-select__wrapper'), wrap,
     'select 与 input 内框共用同一条声明（不会各写一份而漂移）')
}

/* ===========================================================================
 * 4) ★ 与 git HEAD 里旧副本逐字一致
 * ========================================================================= */
console.log('\n== 4) 与旧页面的副本逐字一致 ==')
{
  /** 取某个视图「仍带这三段定义」的最后一个版本。HEAD 命中就直接用；
   *  本轮改动一旦提交，HEAD 就没有了，退到 `git log -S` 找到的那次提交的父提交。 */
  const baseline = (file: string): { src: string; ref: string } | null => {
    const rel = `${VIEW_DIR}/${file}`
    const show = (ref: string): string | null => {
      try {
        return execFileSync('git', ['show', `${ref}:${rel}`],
                            { cwd: ROOT, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })
      } catch { return null }
    }
    const head = show('HEAD')
    if (head !== null && head.includes('.page-header {')) return { src: head, ref: 'HEAD' }
    // HEAD 已经没有这三段（= 本轮改动已提交）→ 退到「删掉它们的那次提交」的父提交
    let commits: string[] = []
    try {
      commits = execFileSync('git', ['log', '-S.page-header', '--format=%H', '-n', '20', '--', rel],
                             { cwd: ROOT, encoding: 'utf8' }).trim().split('\n').filter(Boolean)
    } catch { /* git 不可用 / 不是仓库 → 下面统一判红 */ }
    for (const c of commits) {
      const parent = show(`${c}^`)
      if (parent !== null && parent.includes('.page-header {')) return { src: parent, ref: `${c.slice(0, 7)}^` }
    }
    return null
  }

  // 基线只解析它的 <style> 段（见 styleOf 的注释：整份 SFC 会把 `<style scoped>`
  // 算进「选择器」，紧跟开标签的那条规则必然解析失败）
  const olds = PAGES.map((f) => {
    const b = baseline(f)
    return b === null
      ? { f, ref: '', src: null, style: '' }
      : { f, ref: b.ref, src: b.src, style: styleOf(b.src) }
  })
  for (const o of olds) {
    yes(o.src !== null, `（前提）能取到 ${o.f} 的旧版本（基线 ref：${o.ref || '取不到'}）`)
  }

  // ★★★ 本组最承重的一条。抽到全局的这段 CSS 如果与被删掉的副本有任何一字节
  // 不同（哪怕只是把 `var(--mp-color-text-primary)` 写死成 `#0f172a`，或改一个
  // px），两个旧页面的渲染就会变 —— 而「样式抽全局」本身没有任何测试会发现这件事，
  // 因为类型检查不碰 CSS，页面截图也不会有人去逐像素比。
  // 比对口径 = 「选择器列表 + 全部声明」的归一化文本（剥注释 + 折叠空白）：
  // 注释与缩进不影响渲染，不算差异；**声明只要差一个字符就红**。
  for (const o of olds) {
    if (o.src === null) continue
    for (const cls of HEADER_CLASSES) {
      const now = ruleOf(theme, `.${cls}`)
      const before = ruleOf(o.style, `.${cls}`)
      // ⚠️ 这两条「可解析」不是凑数：`ruleOf` 取不到时返回 null，而下一行的
      //   `eq(null, null)` **是绿的** —— 只留 eq 就等于整组自证（首轮实跑真的踩到：
      //   theme.css 里紧跟注释块的两条规则解析失败，却一路比「通过」）。
      //   所以「双方都取不到」必须在这里先红掉，比对才有意义。
      yes(now !== null, `theme.css 里 .${cls} 规则可解析（取不到就没法比）`)
      yes(before !== null, `${o.f} 的旧副本里 .${cls} 规则可解析`)
      eq(now, before, `★.${cls} 与 ${o.f} 的旧副本逐字一致（渲染不变）`)
    }
  }

  // 反面对照：两页旧副本本来就不一样的话（历史上重抄过一次），单独说出来，
  // 而不是让上面三条 eq 变成「各自都对、整体不同」的假绿。
  const p = ruleOf(olds[0].style, '.page-title')
  const a = ruleOf(olds[1].style, '.page-title')
  eq(p, a, '（对照）两个旧页面原本就是逐字相同的副本（不存在「只迁了其中一个」）')
}

/* ===========================================================================
 * 5) 负向守卫：全仓不得再长出第三份副本
 * ========================================================================= */
console.log('\n== 5) 全仓无本地副本 ==')
{
  const vues: string[] = (readdirSync(new URL('../src/', import.meta.url), { recursive: true }) as string[])
    .filter((p) => p.endsWith('.vue'))
  yes(vues.length > 10, `（前提）扫到了 ${vues.length} 个 .vue`)

  const LOCAL = ['page-header', 'page-title', 'page-subtitle', 'page-filters', 'page-filter-input']
  const offenders: string[] = []
  for (const rel of vues) {
    const src = stripComments(read(`src/${rel}`))
    for (const cls of LOCAL) {
      if (defines(src, cls)) offenders.push(`${rel}: .${cls}`)
    }
  }
  // 缺陷（就是本轮要根治的那个）：同一段样式在 N 个文件里各存一份，改一处忘了
  // 另一处 → 两个页面渲染开始不一致，而且没人说得清哪份才是对的。
  // 资源库 / 全局变量两页接进来时最容易复发（它们会「照抄附近那个页面」）。
  eq(offenders, [], '★全仓没有任何 .vue 自带这套类的定义（没有第三份副本）')

  // 反面对照：用法必须还在有人用 —— 全删干净说明抽错了方向（页面会裸奔）
  const users = vues.filter((rel) => HEADER_CLASSES.some((c) => read(`src/${rel}`).includes(`class="${c}"`)))
  yes(users.length >= 2, `（对照）仍有 ${users.length} 个页面在用 class="page-header" 等`)
}

/* ---------------------------------------------------------------------------
 * ⚠️ 本组守不住什么（写明是为了让下一个人别把它当行为验证）：
 *   - CSS 优先级：全局 theme.css 与页面 scoped 样式同时命中同一个类时谁赢，
 *     断不出来（只能靠浏览器实测）；
 *   - theme.css 的 import 顺序、以及它在打包产物里是否被 tree-shake 掉；
 *   - `:global()` / teleport 之类的作用域问题（本轮这三段不涉及）。
 *   运行时兜底仍是 `npm run vue-tsc` + 浏览器实测。
 * ------------------------------------------------------------------------- */
console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')