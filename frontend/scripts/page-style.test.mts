/**
 * 列表页页头 / 筛选行样式抽到全局 theme.css（2026-10-10）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/page-style.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ================================ 断言清单（7 组）================================
 *   1) theme.css 里有 `.page-header` / `.page-title` / `.page-subtitle` /
 *      `.page-filters` / `.page-filter-input`，且是**全局**样式（无 `:deep()`）、
 *      且 `main.ts` 真的 import 了它
 *   2) ProjectListView / AuditLogsView 不再自带这三段的定义，但模板里的
 *      `class="page-header"` 等**用法仍在**；同文件 `.surface` / `.toolbar`
 *      等其它样式一个都没被误删
 *   3) `.page-filters` 的栅格规格逐字钉死（含那串 min(200px, 100%)）
 *  3b) ★ 2026-10-10 二轮：`.page-title` 22px → 14px（对齐 LogListView 的
 *      `.lg-title`），且**层级靠字重/颜色而不是字号**撑住
 *   4) ★ 抽到全局的值与 **git 历史里两个旧页面的副本逐字一致**
 *      —— ⚠️ `.page-title` 自 2026-10-10 起**例外**：那次是有意改渲染，
 *        所以这一条改成「除 font-size 外逐字一致 + font-size 22→14 逐字钉死」，
 *        比原来的「整条相等」更严（见 group 4 的注释）
 *   5) 负向守卫：全仓其它 `.vue` 也没人自带这套定义（防止第三份副本重新长出来）
 *   6) ★ `.op-code-input` 也抽到全局（BankOpDialog scoped → theme.css），
 *      本地副本已删、死类 `op-expand-dark` 已清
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
 *   ⚠️ 基线是**2026-10-10 之前**的历史快照，所以它记的是 22px 的标题。第二轮
 *     把标题改成 14px 之后，「与基线逐字一致」这条断言按定义就该红了 —— 那不是
 *     回归，是我们**主动**改的渲染。所以 group 4 把 `.page-title` 单列出来：
 *     剥掉 font-size 后要求其余声明仍逐字一致，再把 font-size 的 22 → 14 钉死。
 *     这样既不会因为「改了一处就整组放行」而放松，又不会把有意的改动误判成回归。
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
/**
 * 从一条「选择器 { 声明 }」里**摘掉 font-size 这条声明**，其余原样返回。
 *
 * 用途（2026-10-10 二轮）：标题 22px → 14px 是有意改的渲染，group 4 的
 * 「与 git 基线逐字一致」对它按定义就该红。直接把它移出比对范围就是**放松**
 * —— 那样改任何一个别的属性（字重、颜色、行高、外边距）也照样绿。
 * 正确的做法是「除 font-size 外必须逐字一致」+「font-size 的旧值新值都钉死」，
 * 这样既放过那**唯一**有意的改动，又把其余声明继续按字节锁住。
 */
const withoutFontSize = (rule: string | null): string =>
  (rule ?? '').replace(/(?:^|[;{\s])font-size\s*:[^;}]*/g, ' ').replace(/\s+/g, ' ').trim()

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
/** ⚠️ 2026-10-10 三轮起只剩 ProjectListView —— AuditLogsView 已迁到 .mp-* 骨架。 */
/** ⚠️ 2026-10-11 起为空：ProjectListView 也接入 .mp-* 了，旧骨架
    （.page-header 那五个类）在全仓已无任何消费者。group 2 因此整组跳过，
    group 5 的「用法必须还有人用」反证改成断「旧骨架确实退场了」。 */
const PAGES: string[] = []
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
 * 2) ProjectListView 不再自带定义，但用法仍在，别的样式没被误删
 * ---------------------------------------------------------------------------
 * ⚠️ 2026-10-10 三轮起 PAGES 从两个页面缩到一个：AuditLogsView 已接入
 *    .mp-* 统一骨架，它不再用 .page-header 那三个类，`.surface` / `.toolbar`
 *    也随骨架一起删掉了（查询区改走全局 .mp-query 栅格，卡片角色由 .mp-page
 *    承担）。所以针对它的三条「用法仍在」+ 两条「回归」判定**整体失效**，
 *    换成 AuditLogsView 专属的一组（见 2b）。
 *    ProjectListView 本轮不在统一范围内（用户圈定五页），它继续用
 *    .page-header 那套 —— 所以这条对它的判据原样保留。
 * ========================================================================= */
console.log('\n== 2) ProjectListView 的本地副本已删除、用法仍在 ==')
{
  // ⚠️ PAGES 为空时整组无条件跳过：没有旧骨架页面了，「本地副本已删」这个
  //    守点失去对象。留着空转会让人以为还有页面在用旧骨架。
  if (PAGES.length === 0) {
    console.log('（跳过：旧骨架 .page-header 已无消费者 —— ProjectListView 也已接入 .mp-*）')
  }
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
  }
}

/* ===========================================================================
 * 2b) AuditLogsView 接入 .mp-* 骨架：旧类清干净、新类接上了
 * ---------------------------------------------------------------------------
 * 这组是 group 2 的对偶：那边守「ProjectListView 继续用旧骨架」，这边守
 * 「AuditLogsView 已迁到新骨架」。两边都断，才不会出现「新旧骨架混用」的
 * 中间态（那种状态下五页仍然不是一套样式，而测试全绿）。
 * ========================================================================= */
console.log('\n== 2b) AuditLogsView 已接入 .mp-* 骨架 ==')
{
  const view = stripComments(read('src/views/AuditLogsView.vue'))
  const styleAt = view.indexOf('<style')
  yes(styleAt > -1, 'AuditLogsView：（前提）仍定位得到 <style> 段')
  const style = view.slice(styleAt)

  // 旧骨架的用法必须真的没了（不是只删定义留着 class）
  for (const cls of HEADER_CLASSES) {
    yes(!view.includes(`class="${cls}"`),
       `★AuditLogsView：class="${cls}" 的用法已消失（迁到 .mp-* 了）`)
  }
  // 新骨架必须真的接上了
  yes(/class="mp-page"/.test(view), '★AuditLogsView：最外层是 class="mp-page"')
  yes(/class="mp-sec mp-head"/.test(view), '★AuditLogsView：页头是 .mp-sec.mp-head')
  yes(/class="mp-sec mp-query"/.test(view), '★AuditLogsView：查询栏是 .mp-sec.mp-query')
  yes(/class="mp-sec mp-tbl-scroll"/.test(view), '★AuditLogsView：表格外包 .mp-tbl-scroll')
  // .surface / .toolbar 是**被这次改动删掉**的：留着就是死类（模板不用而样式
  //   还在），下一个人照着加规则会以为「这个页面还有一层卡片」。
  yes(!defines(style, 'surface') && !defines(style, 'toolbar'),
     '★AuditLogsView：.surface / .toolbar 定义与用法都已删（不再是死类）')
  yes(!/class="surface"|class="toolbar"/.test(view),
     '（对照）模板里也没有 class="surface" / class="toolbar" 了')
  // ⚠️ 重置按钮是本轮**新加**的（这页原先只有 查询/导出/清理过期，统一骨架
  //   要求五页都是「查询 + 重置」）。必须连实现一起断 —— 只断模板有按钮的话，
  //   点下去没反应的那种半成品会绿。
  //   2026-10-30：文案已 i18n 化（0059f61），按钮识别改为 onReset 挂点 +
  //   i18n 键（原 <span>重置</span> 字面断言随 i18n 化腐化成假红）。
  yes(/@click="onReset"/.test(view) && /t\('common\.action\.reset'\)/.test(view),
     '★AuditLogsView：查询栏有「重置」按钮（onReset 挂点 + i18n 键）')
  yes(/function onReset\(/.test(view), '★onReset 已实现（不是留了个空壳按钮）')
  yes(/timeRange\.value = null/.test(view),
     '★onReset 连 timeRange 一起清（只清 filters 的话日期选择器还留着，下次查询又带出去）')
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
 * 3b) ★ 标题 22px → 14px（2026-10-10 二轮），层级靠字重/颜色撑住
 * ========================================================================= */
console.log('\n== 3b) 标题字号与副标题的层级 ==')
{
  const title = ruleOf(theme, '.page-title')
  const sub = ruleOf(theme, '.page-subtitle')
  yes(title !== null && sub !== null, '（前提）.page-title / .page-subtitle 规则可解析')

  // 缺陷本体：四个页面（项目 / 审计日志 / 资源库 / 全局变量）都是工具列表页，
  //   它们的标题在同一层导航里。22px 的标题与调用日志页的 14px 标题并排时，
  //   一眼就能看出不是一套东西（LogListView:800 `.lg-title` 就是 14px/600）。
  eq(propOf(title, 'font-size'), '14px', '★标题是 14px（对齐调用日志页的 .lg-title）')
  // ⚠️ 反面对照的**对象换了**（2026-10-10 三轮）：原来比的是 LogListView 的
  //    .lg-title（那时它是唯一一个 14px 的标题，其余四页是 22px，所以要证
  //    「真的对齐了参照物而不是碰巧同号」）。现在五页统一走 .mp-title，一个
  //    真源，不存在「两个地方可能各漂」的情况 —— 所以对照改成「五页的标题
  //    类**都必须是 .mp-title**，谁自带一份本地标题样式谁红」。
  //    这样断比原来的字号相等更强：字号相等只保证数字巧了，这里保证结构同源。
  const vues: string[] = (readdirSync(new URL('../src/', import.meta.url), { recursive: true }) as string[])
    .filter((p) => p.endsWith('.vue'))
  // 五个目标页（本轮统一的页面）
  const UNIFIED = ['AssetLibraryView.vue', 'ProjectVarsView.vue', 'LogListView.vue',
                   'AuditLogsView.vue', 'UserManagementView.vue']
  const LOCAL_TITLE = ['mp-title', 'mp-page', 'mp-head', 'mp-query']
  for (const f of UNIFIED) {
    const src = read(`src/views/${f}`)
    yes(/class="mp-title"/.test(src), `（对照）${f} 用全局 class="mp-title"`)
    for (const cls of LOCAL_TITLE) {
      yes(!defines(stripComments(src), cls),
         `★${f} 没有自带 .${cls} 定义（五页共用一个真源，不许本地再抄一份）`)
    }
  }
  // LogListView 的 .lg-title 必须真的没了（它曾是参照物，留着就是死类 ——
  //   模板不用它而样式还在，会让上面那条「同号是对齐」变成跟空气比）
  const logSrc = stripComments(read('src/views/LogListView.vue'))
  yes(!defines(logSrc, 'lg-title') && !/class="lg-title"/.test(logSrc),
     '★LogListView 的死类 .lg-title 已删（不再有第二处标题样式）')

  // ★ 层级（这一组才是改动的重点）：14 vs 13 只差 1px，字号已经撑不住层级了。
  //   剩下能撑的只有字重与颜色 —— 两条一起钉，少一条层级就糊。
  eq(propOf(title, 'font-weight'), '600', '★标题字重 600（14px 下字重是层级的主要来源）')
  eq(propOf(title, 'color'), 'var(--mp-color-text-primary)',
     '★标题用 text-primary（与副标题的 secondary 拉开一档）')
  eq(propOf(title, 'margin'), '0 0 4px', '★标题下边距仍是 4px（块间距也要留住）')
  eq(propOf(sub, 'font-size'), '13px', '副标题仍是 13px（没跟着标题一起缩）')
  eq(propOf(sub, 'color'), 'var(--mp-color-text-secondary)',
     '★副标题用 text-secondary（与标题的 primary 构成对比）')
  // 字体粗细默认值就是 400，不必声明 —— 但如果有人给副标题也加了 600，
  // 那 14/13 这 1px 的差距就彻底没有任何线索可辨了，所以显式断「不加」。
  yes(!/font-weight/.test(sub ?? ''), '（对照）副标题不额外加粗（否则两行同样重，层级全糊）')
  // ⚠️ 字号不能再大回去：22px 的标题是这个改动的**缺陷本体**，22 会是复发。
  //   这条是有意的收紧 —— 「与基线逐字一致」那条已经因本次改动失效（见 group 4），
  //   如果这里也不钉，「标题字号」这件事就彻底没有任何断言管了。
  yes(propOf(title, 'font-size') !== '22px', '★标题不会退回 22px（那正是本轮要根治的规格）')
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
  //
  // ⚠️ `.page-title` 自 2026-10-10 二轮起**走另一条口径**，不是放行：
  //   基线记的是 22px 的标题，而本轮**有意**把它改成 14px（缺陷本体就是
  //   「四个工具列表页的标题比调用日志大一倍」）。所以对这个类：
  //     ① 剥掉 font-size 后，其余声明仍必须与基线**逐字一致**（字重/颜色/
  //        行高/外边距一个都不许动）；
  //     ② font-size 的旧值（22px）与新值（14px）各自钉死。
  //   若只做 ①不做 ②，等于「字号这条属性从此没人管」；只做 ②不做 ①则是
  //   把整条规则放行 —— 两种都是放松，这里两条都要。
  const RESIZED = new Set(['page-title'])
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
      if (RESIZED.has(cls)) {
        eq(withoutFontSize(now), withoutFontSize(before),
           `★.${cls} 除 font-size 外与 ${o.f} 的旧副本逐字一致（其余渲染不变）`)
        eq(propOf(before, 'font-size'), '22px', `${o.f} 的旧副本标题确实是 22px（基线没跑偏）`)
        eq(propOf(now, 'font-size'), '14px', `★.${cls} 的 font-size 是 14px（22px → 14px 这次有意改动）`)
      } else {
        eq(now, before, `★.${cls} 与 ${o.f} 的旧副本逐字一致（渲染不变）`)
      }
    }
  }

  // 反面对照：两页旧副本本来就不一样的话（历史上重抄过一次），单独说出来，
  // 而不是让上面三条 eq 变成「各自都对、整体不同」的假绿。
  // ⚠️ 2026-10-10 三轮：PAGES 从两页缩到一页（AuditLogsView 迁到 .mp-*），
  //   olds[1] 不存在了。这条对照**只在还有第二页时才有意义**，所以加长度守卫；
  //   不守卫就是 `ruleOf(undefined.style, ...)` 直接 TypeError 崩掉 —— 而崩溃
  //   会被当成「测试挂了」，看不出是判据本身该退场。
  if (olds.length >= 2) {
    const p = ruleOf(olds[0].style, '.page-title')
    const a = ruleOf(olds[1].style, '.page-title')
    eq(p, a, '（对照）两个旧页面原本就是逐字相同的副本（不存在「只迁了其中一个」）')
  } else {
    // ⚠️ 2026-10-11：PAGES 为空 → 连一个旧骨架页面都没有了，跨页副本对照
    //    彻底失去对象。这里断「确实为空」而不是放行 —— 空转的 else 分支会让
    //    group 4 看着还在守东西，其实什么都没守。
    yes(olds.length === 0, '（对照）旧骨架页面已清零，跨页副本对照不再适用')
  }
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
  // ⚠️ 2026-10-10 三轮：旧骨架的消费者从四页缩到一页（ProjectListView）——
  //    资源库/全局变量/审计日志迁到 .mp-*，调用日志/用户管理本来就不用这套。
  //    所以阈值从 >=2 降到 >=1，并额外钉「新骨架有五页在用」：旧骨架退场
  //    不等于没人在用，新骨架没人用才是真退场（五页会集体裸奔）。
  // ⚠️ 2026-10-11：ProjectListView 也迁到 .mp-*，旧骨架**彻底退场**。
  //    反证从「必须还有人用」翻转成「必须已无人在用」—— 旧类若还有消费者，
  //    说明有页面没迁完，而那正是「五页不统一」的漏网页面。
  const users = vues.filter((rel) => HEADER_CLASSES.some((c) => read(`src/${rel}`).includes(`class="${c}"`)))
  eq(users, [], '★旧骨架 .page-header 已无任何消费者（七页全迁 .mp-*，漏一页就不统一）')
  const mpUsers = vues.filter((rel) => read(`src/${rel}`).includes('class="mp-page"'))
  eq(mpUsers.length, 7,
     '★恰有 7 个页面接入 .mp-page（资源库/全局变量/调用日志/调用统计/审计日志/用户管理/项目列表）')
  // 新骨架同样不许有人本地自带定义
  const mpOffenders: string[] = []
  for (const rel of vues) {
    for (const cls of ['mp-page', 'mp-title', 'mp-head', 'mp-query', 'mp-bar', 'mp-pager', 'mp-tbl-scroll']) {
      if (defines(stripComments(read(`src/${rel}`)), cls)) mpOffenders.push(`${rel}: .${cls}`)
    }
  }
  eq(mpOffenders, [], '★全仓没有任何 .vue 自带 .mp-* 的定义（与旧骨架同一条规矩）')
}

/* ===========================================================================
 * 6) ★ `.op-code-input` 抽全局 + 死类 `op-expand-dark` 已清（2026-10-10 二轮）
 * ========================================================================= */
console.log('\n== 6) 暗色代码框 .op-code-input 抽全局 ==')
{
  // 抽全局的动因与 .page-title 同源，但要复用它的是**第二个组件**
  // （ProjectVarsView 的「放大查看」弹窗）。留在 BankOpDialog 的 scoped 里，
  // 那边只能重抄；而 scoped 的 data-v 对不上是**静默失效**（掉回浏览器默认
  // 白底黑字 textarea），类型检查与任何字符串断言都发现不了。
  const code = ruleOf(theme, '.op-code-input')
  yes(code !== null, '（前提）theme.css 里能取到 .op-code-input 规则')
  // 唯一性：追一条同名规则在后面，ruleOf 只认第一条 → 下面全部绿而浏览器
  //   取的是后面那条。与 group 1 的唯一性守卫同一条理由。
  eq(ruleCount(theme, '.op-code-input'), 1, '（唯一性）.op-code-input 在 theme.css 只定义一次')
  eq(ruleCount(theme, '.op-code-input:focus'), 1, '（唯一性）:focus 变体只定义一次')
  eq(ruleCount(theme, '.op-code-input[readonly]'), 1, '（唯一性）[readonly] 变体只定义一次')
  // ⚠️ 只断「有定义」不够：删一个声明（少一条 border-radius）渲染就变了，
  //   而纯 CSS 没有任何运行时兜底。所以把承重的几何逐条钉死。
  eq(propOf(code, 'background'), '#262626', '★代码框底色 #262626（深色卡的正文底）')
  eq(propOf(code, 'color'), '#d4d4d4', '★正文色 #d4d4d4（#1e1e1e 上对比度 11.25:1）')
  eq(propOf(code, 'border'), '1px solid #3e3e3e', '★边框 1px solid #3e3e3e（与卡壳分隔）')
  eq(propOf(code, 'white-space'), 'pre', '★长行不折行（折行会把缩进读乱）')
  eq(propOf(code, 'overflow-x'), 'auto', '长行横向滚动而不是撑破容器')
  yes(/monospace/.test(code ?? ''), '代码框用等宽字体（这是一段代码，不是一段话）')
  // [readonly] 变体不能丢：放大查看弹窗是**只读**的，丢了就退回可编辑态的
  // 亮底，用户会以为能改（实际改了也没地方保存）。
  eq(propOf(ruleOf(theme, '.op-code-input[readonly]'), 'background'), '#232323',
     '★[readonly] 变体还在（只读展示时压暗一档）')

  // 反面对照：本地副本必须真的删干净了。两处消费者（BankOpDialog 的四个
  // textarea + ProjectVarsView 的放大弹窗）都还在用它，只删定义不删用法
  // 会让那些框**整条掉样式**，而没有任何报错。
  const vues: string[] = (readdirSync(new URL('../src/', import.meta.url), { recursive: true }) as string[])
    .filter((p) => p.endsWith('.vue'))
  const locals: string[] = vues.filter((rel) => defines(stripComments(read(`src/${rel}`)), 'op-code-input'))
  eq(locals, [], '★全仓没有任何 .vue 再自带 .op-code-input 的定义（本地副本已删干净）')
  const users = vues.filter((rel) => read(`src/${rel}`).includes('class="op-code-input'))
  // 2026-10-12 二轮：4 → 3，但**不是少了一个消费者，是三处合成了一处**。
  //   BankOpDialog / ProjectVarsView / DataBankDrawer 的放大弹窗原本各写一份
  //   「el-dialog + textarea.op-code-input + 关闭按钮」，本轮抽成共享组件
  //   CodeExpandDialog（顺带让三处都拿到格式化/自动换行/复制/全选 —— 各写一份的
  //   后果是功能漂移：用户要格式化时只有一处有）。于是 .op-code-input 的用法从
  //   3 个文件收敛到 1 个（外加 BankOpDialog 卡内编辑器与 TryRequestCard 各一处）。
  // 这条判据的用意是「全局那一份没被谁本地重定义、且已知的消费者都还在用它」，
  // **不是**「永远只许 N 个消费者」—— 真有正当复用时改这里，比在新组件里重抄一份
  //   #262626 底色（那正是下面 group 5 要防的第三份副本，且 scoped data-v 对不上时
  //   是静默失效）要好。
  eq(users.length, 3,
     '（对照）恰有 3 个组件在用 .op-code-input（CodeExpandDialog + BankOpDialog + TryRequestCard）')

  // 死类：`op-expand-dark` 挂在放大弹窗上却**零条 CSS 定义**（2026-10-10 清理）。
  // 它留着不是「无害」—— 看着像弹窗壳有暗色样式，真有人照着它加规则就会
  // 以为浅色弹窗是既定设计。所以连用法带定义一起断言消失。
  // ⚠️ 判据扫**剥掉注释后**的源码：文件头与弹窗处都留了「这个死类已删」的说明，
  //   那些注释里必然出现这个类名，全文匹配会把说明当成残留（判成恒红的假缺陷）。
  const srcFiles: string[] = (readdirSync(new URL('../src/', import.meta.url), { recursive: true }) as string[])
    .filter((p) => /\.(vue|css|ts)$/.test(p))
  const darkUsers = srcFiles.filter((rel) => stripComments(read(`src/${rel}`)).includes('op-expand-dark'))
  eq(darkUsers, [], `★死类 op-expand-dark 已无任何定义/用法（扫了 ${srcFiles.length} 个源码文件）`)
  // 反面对照：BankOpDialog 的文件头必须**留下**这条说明 —— 删类不删说明，
  // 下一个人会以为这里从来没挂过东西，又把它加回去。
  yes(/op-expand-dark/.test(read('src/components/workbench/BankOpDialog.vue')),
     '（对照）BankOpDialog 仍留有「死类已删」的说明注释（防复发）')
}

/* ---------------------------------------------------------------------------
 * == 7) 设置页共享类 + 开关/勾选文字降权（2026-10-10）==
 *
 * 这组是被一次**真实事故**逼出来的：theme.css 被另一轮并行改动整体覆盖时，
 * 下面这几个类被连带删掉了，而两个 .vue 还在引用它们 —— 页面照常渲染、
 * 没有任何报错，只是样式悄悄失效（「字体样式怎么没改好」）。
 * 纯 CSS 文件没有运行时兜底，唯一的护栏就是这里的存在性断言。
 */
console.log('\n== 7) 设置页共享类 / 开关勾选文字 ==')
{
  // 存在性 + 关键声明逐条钉住
  // ⚠️ 声明字符串要跟 ruleOf 的输出同形：norm() 只折叠空白、不吃掉冒号后的空格，
  //   所以是 "font-size: 18px" 而不是 "font-size:18px"（踩过一次，全红）。
  const need = [
    ['.mp-page-head', ['display: flex', 'margin-bottom: 12px']],
    ['.mp-page-head h2', ['font-size: 14px']],
    ['.mp-item-name', ['font-size: 14px', 'font-weight: 400', 'var(--mp-color-text-regular)']],
    ['.mp-item-desc', ['font-size: 12px', 'var(--mp-color-text-secondary)']],
    ['.el-checkbox', ['--el-checkbox-font-weight: 400']],
    ['.el-checkbox__label', ['font-weight: 400', 'var(--mp-color-text-secondary)']],
    ['.el-switch__label', ['font-weight: 400', 'var(--mp-color-text-secondary)']],
    ['.el-switch__label.is-active', ['var(--mp-color-primary)']],
    ['.el-checkbox__input.is-checked + .el-checkbox__label', ['var(--mp-color-text-secondary)']],
  ] as const
  for (const [sel, decls] of need) {
    const rule = ruleOf(theme, sel)
    yes(rule !== null, `7.x ${sel} 在 theme.css 里存在`)
    for (const d of decls) {
      yes(rule !== null && rule.includes(d), `7.x ${sel} 含 ${d}`)
    }
  }

  // ★.mp-item-name 必须是 text-regular（跟 el-form-item__label 同色），
  //   写成 text-primary 会让「字号字重都一样、唯独深浅差一档」——
  //   这正是统一后仍被报「字体不一样」的残余部分。
  const name = ruleOf(theme, '.mp-item-name')
  yes(name !== null && !name.includes('--mp-color-text-primary'),
    '7.y .mp-item-name 不用 text-primary（否则与表单 label 深浅不一档）')

  // 引用侧：类不能只在 theme.css 有、页面却没用；也不能页面用了、主题里没有
  const sysv = read('src/views/SystemSettingsView.vue')
  const prjv = read('src/views/ProjectSettingsView.vue')
  yes(/class="mp-page-head/.test(sysv) && /class="mp-page-head/.test(prjv),
    '7.y 两个设置页都在用 .mp-page-head')
  yes(/mp-item-name/.test(sysv), '7.y 系统设置在用 .mp-item-name')
  yes(!/\.mp-page-head\s*\{/.test(stripComments(read('src/views/SystemSettingsView.vue') + read('src/views/ProjectSettingsView.vue'))),
    '7.y 两个设置页都没有本地重定义 .mp-page-head（避免 scoped 副本漂移）')
}

/* ---------------------------------------------------------------------------
 * ⚠️ 本组守不住什么（写明是为了让下一个人别把它当行为验证）：
 *   - CSS 优先级：全局 theme.css 与页面 scoped 样式同时命中同一个类时谁赢，
 *     断不出来（只能靠浏览器实测）；
 *   - theme.css 的 import 顺序、以及它在打包产物里是否被 tree-shake 掉；
 *   - `:global()` / teleport 之类的作用域问题（本轮这三段不涉及）；
 *   - `.page-title` 的字号是「与 LogListView 对齐」这个**意图**：本组只能证明
 *     两处字号相等（+ 本轮钉的 14px），证不了「14px 就是对的」——那是设计决定，
 *     要改只能连参照物一起改，然后这两条会一起红（那正是我们要的行为）。
 *   运行时兜底仍是 `npm run vue-tsc` + 浏览器实测。
 * ------------------------------------------------------------------------- */
/* ===========================================================================
 * 7) ★ 2026-10-28：接入 .mp-page 的页面，其「会溢出的一屏」必须自己成为滚动区
 *
 * 背景（用户提问「使用统计是否应该和调用日志等页面一样保持一屏兼容」引出的真缺陷）：
 *   .mp-page 锁了 `max-height: calc(100vh - 52px)` + `overflow: hidden`，
 *   注释写明「卡片最高一屏，超出由表格内部滚」。调用日志靠 .mp-tbl-scroll 做到了；
 *   而 LogStatsView 的内容天然更高（5 卡片 + 趋势图 + 两张并排表），它的
 *   .stats-body 是 overflow:visible，于是超出部分被
 *   **hidden 直接切掉**——1440×900 实测超出 873px：趋势图下半、状态码分布、
 *   未命中路径全部不可达，页面自身也不出滚动条。
 *
 *   ⚠️ 这个缺陷**量不出来**：documentElement.scrollHeight 被祖先的 hidden 掩盖，
 *     读数是 900（== 视口），看着像"一屏兼容、很健康"。必须逐层量
 *     `.mp-page.scrollHeight vs clientHeight` 与每个子段的 overflow-y 才发现。
 *     所以这条判据守的是「结构上必须是滚动区」，不是守某个像素值。
 *
 * 本组能守的：.mp-page 直接子段里，overflow-y 不是 visible 的那一段必须存在，
 *   且必须是 flex:1 1 auto + min-height:0 + overflow-y:auto 三件套
 *   （照 .mp-tbl-scroll 口径；缺 min-height:0 时 flex 子项不会被压缩，
 *   卡片照样被顶出视口）。
 * 本组守不住的（同文件末段说明）：CSS 优先级、实际滚动量、内容是否真的可达 ——
 *   那些靠浏览器实测（本次已实测 scrollTop 0→873、末行完整可见）。
 * --------------------------------------------------------------------------- */
{
  const stats = read('src/views/LogStatsView.vue')
  const statCss = styleOf(stats)

  /* ① .stats-body 必须同时是滚动区（类是拼接上去的，不是另起一个类） */
  yes(/class="mp-sec stats-body stats-scroll"/.test(stats),
     'LogStatsView 的 stats-body 同时挂 stats-scroll（不新起类名，沿用 .mp-sec 结构）')

  /* ② 三件套逐条钉：flex 收缩 + min-height:0 + overflow-y:auto。
     ⚠️ 必须切出规则体再查：全文件搜会命中 .mp-tbl-scroll 或别处的同名声明
        （同族假绿踩过 5 次，其中一次就是 CSS 正则贪吃抓到别的规则）。 */
  const m = /\.stats-body\.stats-scroll\s*\{([^}]*)\}/.exec(statCss)
  yes(!!m, 'theme/vue 里有 .stats-body.stats-scroll 规则体（切不出=假绿，必须红）')
  const body = m?.[1] ?? ''
  yes(/flex:\s*1 1 auto/.test(body), 'stats-scroll 用 flex:1 1 auto（让出剩余高度）')
  yes(/min-height:\s*0/.test(body),
     'stats-scroll 有 min-height:0（缺它 flex 子项不被压缩，卡片会被顶出视口）')
  yes(/overflow-y:\s*auto/.test(body), 'stats-scroll overflow-y:auto（超出部分本地滚，不被 hidden 切死）')

  /* ③ 反向：不许退回 overflow:visible —— 那正是缺陷本体 */
  const visibleRule = /\.stats-body\s*\{[^}]*overflow[^}]*\}/.exec(statCss)
  yes(!visibleRule, '.stats-body 没有再写 overflow（退回 visible 就是退回缺陷）')

  /* ④ 元断言：.mp-page 的 max-height 锁必须还在。
     有人若把 max-height 去掉来"修"这个页，五页等高就没了 —— 那是拿一个缺陷
     换另一个缺陷，这里要红。 */
  const themeCss = read('src/styles/theme.css')
  yes(/max-height:\s*calc\(100vh - 52px\)/.test(themeCss),
     '.mp-page 的 max-height 仍在（不许靠去掉它来"修"溢出）')
  yes(/\.mp-page\s*\{[^}]*overflow:\s*hidden/.test(themeCss.replace(/\/\*[\s\S]*?\*\//g, '')),
     '.mp-page 仍是 overflow:hidden（它与 max-height 配套，见 theme.css 注释）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
