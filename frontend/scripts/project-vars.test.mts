/**
 * 全局变量页列表化改版的源码形状断言（2026-10-10，规格
 * `docs/superpowers/specs/2026-10-10-project-vars-list-design.md` §2 / §4 / §5.2）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/project-vars.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ============================== 断言清单（7 组）==============================
 *   0) 前提：三段源码定位得到，读到的是本轮那一版
 *   1) 页头（§2 §4.2）：「刷新」按钮消失、`page-header/title/subtitle` 全局类、
 *      标题与副标题**上下堆叠**、旧四类删干净
 *   2) 筛选行（§4.1）：`el-form :inline class="page-filters"` + **label="变量名"**
 *      + label-width 72px + 变量名框 + 「查询」「重置」两按钮 + Enter 快捷键 +
 *      「改了字不自动查」+ 全局栅格（轨宽为 label 让出 72px）
 *   2b) 2026-10-10 二轮：「新建变量」从页头**挪进筛选行**且紧跟「重置」，
 *      `.vars-actions` 连模板带样式一起删干净、canEdit 门禁仍在
 *   2c) 2026-10-10 二轮：值列「查看/隐藏」改**图标式**（View/Hide + tooltip +
 *      `<span>` 包一层应付 disabled 时 tooltip 失灵）
 *   2d) 2026-10-10 二轮：值列「放大」弹窗（⛶ 触发 → 只读 textarea → 先拉明文）
 *   3) 分页器（§4.3）：表格下方 `el-pagination`，四个绑定齐全、layout 逐字钉死、
 *      不开 sizes、`onPageChange` 落到 `reload` 且 reload 钳页码
 *   4) 明文/掩码的跨页取舍（§4.4）：切页/查询/重置**不清**明文缓存，
 *      换项目与保存/删除仍按 id 精确清；值列默认 masked=true
 *   5) api 层（§4 契约）：`listVariables` 返回 `{items,total}` 信封、
 *      `page`/`page_size`/`keyword`/`masked` 四个 query 参数，以及**第二个消费者**
 *      `DataBankDrawer.vue` 也读 `.items`（规格 §3.2 漏了它，见下）
 *
 * ⚠️ 本文件与 `asset-library-edit.test.mts` / `page-style.test.mts` 同一性质：
 *   **源码形状断言，只管字符串不管运行时**。仓库没有 vitest / jsdom 也没有 SFC
 *   编译链，`.vue` 在 node 运行器里 import 不了（`<script setup>` 挂不上组件树）。
 *   运行时兜底是 `npm run vue-tsc`（模板表达式类型检查）+ 浏览器实测。
 *
 * ⚠️ **否定式守卫一律扫「剥掉注释后的源码」**：本轮在页头 / 函数上写了长注释，
 *   注释里必然出现「刷新」「vars-title」这些字面量（本文件第 1、4 组要判的正是
 *   「它们已消失」），全文匹配会把自己写的解释判成违规 —— 已被骗过四次，先例见
 *   `asset-library.test.mts` 9f / 9e。二轮又新增了三处「已删除/已挪走」的说明
 *   注释（`.vars-actions`、`文字按钮查看/隐藏`、`掩码串放大没意义」），凡是要判
 *   「这个东西没了」的守卫都必须剥注释，否则会判成恒红的假缺陷。
 *
 * ★ 本文件做过**变异测试**（沙盒副本，跑在 /tmp 的临时目录里，绝不改工作区）：
 *   23 处变异（删查询按钮的 @click / 整个删掉分页器 / 去掉 Enter / 页头退回旧类 /
 *   把「切页清空明文」加回 reload / onQuery 不回第 1 页 / 去掉 MAX_PAGE 钳制 /
 *   api 退回返回数组 / query 参数名写成驼峰 pageSize / 换项目不清缓存 /
 *   编辑前不拉明文 / DataBankDrawer 读旧 .data / 本页自带 .page-filters 栅格 …）
 *   **全部被捕获，0 处 ESCAPED**。首轮有两条判据太松，收紧后重跑才全绿：
 *   ①`/(for|while)/` 断「ensurePlaintext 会翻页找」——`for (…) { if (p>1) break; … }`
 *     也是循环，却只取第 1 页（实测 ESCAPED），补钉「请求用的是循环变量 p」
 *     +「整个循环只有 total 判据这一个 break」；
 *   ②`/masked: true/` 断「列表默认掩码」——reload 里有两处调用（主请求 +
 *     删完最后一页的回退请求），只断「含」的话主请求被去掉照样绿（实测 ESCAPED），
 *     改为「每一次 listVariables 调用都带 masked: true」的计数比对。
 *
 * ⚠️ **本组守不住什么**（写明是为了让下一个人别把它当行为验证）：
 *   - `reload` 里 `rows.value = data.items` 与 `data.items` 为空时的回退分支；
 *   - 分页器 `:current-page` 与内部状态是否真的同步（EP 自己会纠正显示值）；
 *   - 「翻到第 3 页的变量点编辑能不能拿到明文」——断的是「ensurePlaintext 会翻页
 *     去找」这个形状，读不出它翻几页、翻到没有；
 *   - 二轮新增的 `el-tooltip` / `<span>` 包裹只断**形状**：断不出运行时鼠标真的
 *     停在上面积累了 tooltip（那要浏览器实测，见 BankOpDialog:168 的同款先例）。
 *
 * ★ 规格与代码不符一处（本文件的断言按**代码事实**写，不迁就规格原文）：
 *   规格 §3.2 写「`list_variables` 只有 `ProjectVarsView.vue` 一个前端消费者」，
 *   实际还有 `DataBankDrawer.vue`（变量 Tab）。响应换信封后它同样要改读
 *   `.data.items`，否则抽屉变量表整个空掉且**不报错**。所以第 5 组把它钉住。
 *
 * ⚠️ 二轮还有两处是**按用户要求推翻规格 §4.2**的，断言跟着改并在此说明：
 *   - §4.2 写「新建变量留在页头右侧」，二轮用户原话是「新增变量丢在查询后面」→
 *     挪进筛选行（见 2b 组）。这不是放松：canEdit 门禁、按钮规格、点击行为
 *     都被重新钉了一遍，只是位置判据从「在 header 里」换成了「在 filter 里、
 *     且排在重置之后」。
 *   - §4.1 写「只有一个筛选项，不用 label」，二轮用户要求照调用日志页加
 *     `label="变量名"`（见第 2 组）。label 吃掉 72px，栅格轨宽必须同步让位，
 *     否则输入框被压到 128px —— 两条一起钉。
 */
import { readFileSync } from 'node:fs'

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

const view = readFileSync(new URL('../src/views/ProjectVarsView.vue', import.meta.url), 'utf8')
const api = readFileSync(new URL('../src/api/bank.ts', import.meta.url), 'utf8')
const theme = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const drawer = readFileSync(new URL('../src/components/workbench/DataBankDrawer.vue', import.meta.url), 'utf8')

/** 剥掉 HTML 注释（注释里写 `class="page-title"` 能把判据骗过）。 */
const stripTpl = (s: string): string => s.replace(/<!--[\s\S]*?-->/g, '')
/* ⚠️ 读 theme.css 的**块**必须先用这个：`.mp-tbl-scroll\s*\{([^}]*)\}` 这类
   `[^}]*` 正则遇到 CSS 注释里的 `}` 会当场截断（注释是被正则"看见"的）。
   2026-10-29 实测：往 .mp-tbl-scroll 里加一条带 `.el-table { flex:1 1 auto }`
   的注释，下面「★.mp-tbl-scroll 是 overflow:auto」就红了 —— 而声明本身没动。
   本仓已有多个守卫吃过这个亏（mp-ops.test.mts 的 stripCss），这里补齐。 */
const stripCss = (s: string): string => s.replace(/\/\*[\s\S]*?\*\//g, '')
/** 剥掉 JS 注释。⚠️ 会吃掉字符串里的 `//`，故只用于否定式守卫（本格无 URL）。 */
const stripCode = (s: string): string =>
  s.replace(/\/\/[^\n]*/g, '').replace(/\/\*[\s\S]*?\*\//g, '')
/** 全文剥注释（模板 + JS + CSS）：供「旧类已删干净」这类整篇否定式守卫用。 */
const stripAll = (s: string): string => stripCode(stripTpl(s))
/** 取某文件全部 `<style>` 段（供「本页没自带全局类定义」那条负向守卫）。 */
const styleOf = (vue: string): string =>
  [...vue.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map((m) => m[1]).join('\n')

const tplStart = view.indexOf('<template>')
const scriptStart = view.indexOf('<script setup')
const styleStart = view.indexOf('<style scoped>')

const tpl = stripTpl(view.slice(tplStart, scriptStart))
const code = stripCode(view.slice(scriptStart, styleStart))
const style = styleOf(view)

/** 取从 `function name(` 起的函数体（到顶格 `}` 为止）；找不到返回 ''。 */
const fnBody = (name: string): string => {
  const at = code.indexOf(`function ${name}(`)
  if (at < 0) return ''
  const end = code.indexOf('\n}\n', at)
  return end < 0 ? '' : code.slice(at, end)
}
/** 取「标签 + 内层第一个同级结束标签」的整段源码；定位不到返回 ''。 */
const blockAround = (src: string, openRe: RegExp, closeTag: string): string => {
  const m = openRe.exec(src)
  if (m === null) return ''
  const at = m.index
  const end = src.indexOf(closeTag, at)
  return end < 0 ? '' : src.slice(at, end + closeTag.length)
}
/**
 * 取某个 `el-button` 的**整段**源码，按它文案的 i18n 键定位。
 *
 * ⚠️ 2026-10-30 起按**键名**定位而不是中文文案：这个页面的按钮文案已全部
 *   i18n 化（`t('common.action.search')`），原来按 `<span>查询</span>` 找的
 *   判据从此**恒假** —— 而恒假的断言与通过的断言输出一样，21 条断言全绿
 *   却一条都没在守东西（实测：i18n 之后 project-vars 21 条红）。
 *   键名不随界面语言变，也不会被译者改掉，是更稳的锚点。
 *
 * ⚠️ 仍不能写成 `/<el-button[\s\S]*?t\("key"\)[\s\S]*?<\/el-button>/`：
 *   那条正则会从文件里**最早**那个 `<el-button` 起匹配，把后续按钮一起吞进去
 *   —— 于是「查询按钮掉了 @click」这种变异照样绿。所以先定位键，再向前找
 *   最近的 `<el-button`。
 */
const buttonWith = (src: string, key: string): string => {
  const at = src.indexOf(`t('${key}')`)
  if (at < 0) return ''
  const openAt = src.lastIndexOf('<el-button', at)
  const end = src.indexOf('</el-button>', at)
  return openAt < 0 || end < 0 ? '' : src.slice(openAt, end + '</el-button>'.length)
}

/**
 * 取一个 `.mp-sec` 区块的整段源码：从 `<div class="mp-sec xxx">` 到**下一个**
 * `.mp-sec` 开始处为止。
 *
 * ⚠️ 不能复用 blockAround(..., '</div>')：新区块里嵌套 div（.mp-query 里有
 *   .mp-query-body > .mp-grid > .mp-fld），第一个 `</div>` 是 .mp-fld 的收尾，
 *    整段会被截断 —— 于是「按钮在不在查询栏里」这类判据全部假红。
 *    按「下一个 mp-sec 起点」切才与真实区块边界一致。
 */
const mpSection = (src: string, cls: string): string => {
  const open = new RegExp(`<div\\b[^>]*class="mp-sec ${cls}"[^>]*>`).exec(src)
  if (open === null) return ''
  const from = open.index
  // ⚠️ 必须从**开标签结束之后**再找下一个 mp-sec：`class="mp-sec mp-head"`
  //    自身就含 `class="mp-sec ` 这个前缀，从 from+1 找会命中自己，切片只剩
  //    `<div ` —— 于是块内所有判据一起假红。
  const after = from + open[0].length
  const next = src.indexOf('class="mp-sec ', after)
  return next < 0 ? src.slice(from) : src.slice(from, next)
}
const headerBlock = mpSection(tpl, 'mp-head')
const queryBlock = mpSection(tpl, 'mp-query')
const pagerBlock = (() => {
  const m = /<el-pagination\b[\s\S]*?\/>/.exec(tpl)
  return m === null ? '' : m[0]
})()
// 筛选项输入框：现在直接挂在 .mp-grid 里（不再有 el-form-item 包着）
const searchInput = (() => {
  const m = /<el-input\b[^>]*v-model="keyword"[\s\S]*?\/>/.exec(queryBlock)
  return m === null ? '' : m[0]
})()

/* ===========================================================================
 * 0) 前提
 * ========================================================================= */
console.log('\n== 0) 前提 ==')
{
  yes(tplStart > -1 && scriptStart > tplStart && styleStart > scriptStart,
     '（前提）模板段 / script 段 / style 段都定位得到')
  yes(api.includes('listVariables') && theme.includes('.page-filters'),
     '（前提）api/bank.ts 与 theme.css 都读得到')
}

/* ===========================================================================
 * 1) 页头（规格 §2 / §4.2）
 * ========================================================================= */
console.log('\n== 1) 页头：删「刷新」+ 统一骨架 .mp-* + 无描述 ==')
{
  // ── 1.1 「刷新」按钮消失 ──────────────────────────────────────────────────
  // 缺陷：刷新按钮与「查询」重复，且它拉的是**未筛选的全量** —— 用户筛完变量名
  // 点一下刷新，筛选条件还在、列表却换成服务端的第一页，看起来像「筛选失效」。
  // ★ 判据扫剥掉注释后的模板：页头注释里写了「页头没有『刷新』按钮」。
  yes(headerBlock !== '', '（前提）能定位到 `<div class="mp-sec mp-head">` 整段')
  yes(!/刷新/.test(headerBlock), '★页头里已无「刷新」文案')
  yes(!/>刷新</.test(tpl), '★全模板已无「刷新」按钮')
  // 反面对照：icon 也得走。留一个 `<el-icon><refresh /></el-icon>` 的空按钮更糟
  //（按钮还在、只是没字），所以单独断一遍图标。
  // ⚠️ 断的是 `<refresh />` 整串，不是 `<refresh` 前缀 —— `<refresh-left />`
  //   是「重置」按钮的图标，`<refresh` 会连它一起命中，这条判据就成了恒假。
  yes(!/<refresh\s*\/?>/.test(tpl), '★refresh 图标也从模板里消失（不是留了个空壳按钮）')
  yes(!/import \{[^}]*\bRefresh\b[^}]*\} from '@element-plus\/icons-vue'/.test(code),
     '（对照）script 里也不再 import Refresh 图标')
  // ⚠️ 反面对照：`reload` 必须还在 —— 它是查询/重置/切页/保存后的内部实现，
  //   删掉它等于把整个列表页的数据通路一起删掉（且编译不报错）。
  yes(/async function reload\(/.test(code), '★reload() 仍在（按钮删了不等于实现删了）')
  // 「查询」按钮要 loading 态，否则点了之后没有任何反馈
  yes(/:loading="loading"/.test(buttonWith(tpl, 'common.action.search')), '「查询」按钮带 :loading="loading"')

  // ── 1.2 统一骨架类 ───────────────────────────────────────────────────────
  yes(/<h1 class="mp-title">\{\{ t\('projectVars\.pageTitle'\) \}\}<\/h1>/.test(headerBlock),
     '标题用 <h1 class="mp-title">')
  // ★ 页面描述**已移除**（2026-10-10 三轮，用户「把页面描述去掉，没什么用」）。
  //   断死它：副标题是「唯一说明变量怎么引用/值为什么是掩码」的那行字，删掉
  //   之后用户看到 `abc***` 会以为变量本身就是这个值 —— 所以这里同时断
  //   ① 本页不再有副标题节点；② 那句文案没有漂到别处（比如查询栏 label）。
  yes(!/page-subtitle/.test(tpl), '★本页已无副标题节点（描述已按需求移除）')
  yes(!/vars\.project\.名/.test(tpl),
     '★「模板用 ${vars.project.名} 引用」那句说明没有漂到别处（删就删干净）')
  yes(/class="mp-sec mp-head"/.test(tpl), '★页头用统一骨架 .mp-sec.mp-head（不再 .page-header）')
  yes(!/class="page-header"/.test(tpl), '（对照）旧骨架 .page-header 的用法已消失')

  // ── 1.3 `.vars-actions` 整个消失（2026-10-10 二轮：按钮挪进筛选行）───────
  // ⚠️ 扫**剥掉注释后**的源码：模板里留了「它已挪进筛选行」的说明注释，
  //   全文匹配会把那段说明判成残留（恒红的假缺陷）。
  yes(!/vars-actions/.test(stripAll(view)),
     '★.vars-actions 连模板带样式彻底消失（页头不再有按钮组）')
  yes(buttonWith(tpl, 'projectVars.newVar').length > 0, '（防误伤）「新建变量」按钮本身还在（只是换了位置）')

  // ── 1.4 旧四类删干净（§2 明确要求）────────────────────────────────────────
  for (const cls of ['vars-head', 'vars-title', 'vars-hint']) {
    yes(!new RegExp(cls).test(stripAll(view)), `★旧类 ${cls} 已彻底消失（定义与用法都没有）`)
  }
  // ⚠️ 定义式判据（`.mp-title {`）与用法式（`class="mp-title"`）要分开：
  //   本页**不许自带定义**，但**必须**在用全局类。
  yes(!new RegExp('\\.mp-title\\s*[,{]').test(stripAll(view)), '本页没有自带 .mp-title 定义')
  yes(!new RegExp('\\.mp-page\\s*[,{]').test(stripAll(view)), '本页没有自带 .mp-page 定义')
  for (const cls of ['vars-value', 'vars-empty', 'vars-ops', 'vars-op']) {
    yes(new RegExp(`\\.${cls}\\b`).test(stripAll(style)), `（回归）页面专属的 .${cls} 样式还在`)
  }
  // 2026-11-12：操作列的放大按钮移除（点值本身已可放大，按钮是重复入口）。
  // 连样式带引用一起断 —— 只断按钮旧类的话，import 与 i18n 残留检测不到。
  yes(!/FullScreen|<full-screen/.test(stripAll(view)), '★操作列放大按钮已移除（无 FullScreen/full-screen 引用）')
  yes(!/projectVars\.expand\b/.test(stripAll(view)), '★「放大查看」tooltip 引用已删干净')
  // ⚠️ `.vars-page-bar` 是**被这次改动删掉**的那个类（分页改走全局 .mp-pager）。
  //   必须双向都断：定义没了、用法也没了 —— 只断定义的话，模板里留一个
  //   class="vars-page-bar" 照样绿，而那个元素会整条掉样式。
  yes(!/vars-page-bar/.test(stripAll(view)),
     '★.vars-page-bar 定义与用法都已删（分页改走全局 .mp-pager）')
  const mpPager = /\.mp-pager\s*\{([^}]*)\}/.exec(stripCss(theme))?.[1] ?? ''
  yes(mpPager !== '', '（前提）theme.css 里有 .mp-pager 定义（分页样式有着落）')
}

/* ===========================================================================
 * 2) 查询栏（规格 §4.1，2026-10-10 三轮改走 .mp-query）
 * ========================================================================= */
console.log('\n== 2) 查询栏：变量名 + 查询/重置 ==')
{
  yes(queryBlock !== '', '（前提）能定位到查询栏 `div.mp-sec.mp-query` 整段')
  yes(/class="mp-sec mp-query"/.test(queryBlock), '★查询栏用统一骨架 .mp-sec.mp-query')
  // 前置「查询栏」label：这是图 3 明确要的（查询栏需要有前置标题）
  // ⚠️ 2026-10-10：前置的「查询栏」label 已移除（用户看原型后决定去掉，
  //   尽管图 3 当初写的是「查询栏需要有前置标题」）。这条从「必须有」翻成
  //   「必须没有」—— 否则下一个人照着旧规格又加回来，而没人会注意到。
  yes(!/mp-query-label/.test(queryBlock), '★查询栏无前置标题 label（已按需求移除）')
  yes(!/class="mp-query"/.test(queryBlock) || !/查询栏/.test(queryBlock),
     '（对照）查询栏区块里也不再有「查询栏」这三个字')
  // 按钮组容器
  // ⚠️ 两条都断前缀而不是全等：按钮组现在是 class="mp-acts mp-acts--wide"
  //    （3 个按钮横跨 2 列），栅格是 class="mp-grid mp-grid-fixed"（五页统一列基准）。
  yes(/class="mp-acts[^"]*"/.test(queryBlock), '★按钮组在 .mp-acts 里（窄屏可整组换行）')
  // 栅格来自全局 .mp-grid，本页不自定义
  yes(/class="mp-grid[^"]*"/.test(queryBlock), '★筛选项栅格用全局 .mp-grid（不在本页自定义）')
  // 2026-10-29：六页统一收到 4 列上限（.mp-grid--4），基准从 5 列变 4 列。
  // 断前缀不断全等：后面还会挂变体类，写死全等会漏。
  yes(/class="mp-grid mp-grid-fixed mp-grid--4"/.test(queryBlock),
     '★栅格是 mp-grid-fixed + --4（六页同一套 4 列基准，输入框宽度才统一）')
  // ⚠️ 2026-10-29：「新建变量」搬走后查询栏只剩 查询/重置 两枚，不再需要
  //   --wide（那是给 3 枚按钮占 2 列用的）。改成**反向**断言：谁把 --wide
  //   加回来，说明按钮数又涨了，得重新核对栅格列数。
  yes(!/mp-acts--wide/.test(queryBlock),
     '★查询栏按钮组不再带 --wide（2026-10-29 起只有 2 枚按钮）')
  yes(!/\.mp-grid\s*[,{]/.test(stripAll(view)), '★本页没有自带 .mp-grid 定义（负向守卫）')
  const globalGrid = /\.mp-grid\s*\{([^}]*)\}/.exec(stripCss(theme))?.[1] ?? ''
  yes(/display:\s*grid/.test(globalGrid), '（前提）theme.css 的 .mp-grid 是 grid')
  yes(/grid-template-columns:\s*repeat\(auto-fit,\s*minmax\(min\(200px,\s*100%\),\s*1fr\)\)/.test(globalGrid),
     '★全局栅格仍是 auto-fit minmax(min(200px,100%),1fr)')

  // ── 2.1 变量名框（带 label，照调用日志页）────────────────────────────────
  yes(searchInput !== '', '（前提）能定位到绑 keyword 的那个 el-input')
  yes(/:placeholder="t\('projectVars\.searchVarPH'\)"/.test(searchInput), '变量名框 placeholder 是「搜索变量名」')
  yes(/clearable/.test(searchInput), '变量名框可清空')
  yes(/class="page-filter-input"/.test(searchInput), '变量名框用全局 class="page-filter-input"')
  // ★ Enter 快捷键：§4.1 的触发规则表里明确保留。
  //   三轮改法：不再逐个 el-input 挂 @keyup.enter，改成 `<form @submit.prevent>`
  //   包住整个查询栏 —— 任何一个输入框里回车都会 submit，新增筛选项时
  //   不用记得再补一条 @keyup.enter（漏补就是「有的框能回车、有的不能」）。
  yes(/<form class="mp-query-body" @submit\.prevent="onQuery\(\)">/.test(queryBlock),
     '★查询栏是 <form @submit.prevent="onQuery()">（任意输入框回车即查）')
  // ⚠️ label 现在由 .mp-fld 自带的 <span class="mp-fld-l"> 承担（不再是
  //   el-form-item 的 label 位），所以「给 label 让 72px」那套补丁不复存在。
  const fldBlock = (() => {
    const at = queryBlock.indexOf('v-model="keyword"')
    if (at < 0) return ''
    const open = queryBlock.lastIndexOf('<div class="mp-fld">', at)
    return open < 0 ? '' : queryBlock.slice(open, at)
  })()
  yes(/<span class="mp-fld-l">\{\{ t\('projectVars\.fieldVarName'\) \}\}<\/span>/.test(fldBlock),
     '★变量名框所在的 .mp-fld 带 label 文案（不是绑在别的项上）')

  // ── 2.2 「查询」按钮 ─────────────────────────────────────────────────────
  const queryBtn = buttonWith(queryBlock, 'common.action.search')
  yes(queryBtn !== '', '（前提）能定位到「查询」按钮')
  yes(/@click="onQuery\(\)"/.test(queryBtn), '★「查询」按钮调 onQuery')
  yes(/type="primary"/.test(queryBtn), '「查询」是主按钮')
  yes(/<el-icon><search \/><\/el-icon>/.test(queryBtn), '「查询」带 search 图标')
  yes(/function onQuery\(/.test(code), '★onQuery 已实现（不是留了个空壳按钮）')
  const onQuery = fnBody('onQuery')
  yes(onQuery !== '', '（前提）能定位 onQuery 函数体')
  // ⚠️ 必须断「回第 1 页」：换了关键字还停在第 5 页，多半是空列表，用户看着像
  //   「搜不到」。断的是 `reload(1)` 整串，不是「含 reload」——
  //   `reload(page.value)` 也含 reload，却不会把页码拨回 1。
  yes(/reload\(1\)/.test(onQuery), '★onQuery 回第 1 页再查（reload(1)，不是留在当前页）')
  yes(!/clearPlaintext\(/.test(onQuery), '查询不清明文缓存（跨页保留明文，§4.4）')

  // ── 2.3 「重置」按钮 ─────────────────────────────────────────────────────
  const resetBtn = buttonWith(queryBlock, 'projectVars.reset')
  yes(resetBtn !== '', '（前提）能定位到「重置」按钮')
  yes(/@click="onResetFilters"/.test(resetBtn), '★「重置」按钮调 onResetFilters')
  yes(/<el-icon><refresh-left \/><\/el-icon>/.test(resetBtn), '「重置」带 refresh-left 图标')
  const onReset = fnBody('onResetFilters')
  yes(onReset !== '', '（前提）能定位 onResetFilters 函数体')
  yes(/keyword\.value = ''/.test(onReset), '★重置清空 keyword')
  yes(/reload\(1\)/.test(onReset), '★重置回第 1 页并重新请求')
  // 只清输入框、不重查 = 「看着空了、列表还是老的」
  yes(!/clearPlaintext\(/.test(onReset), '重置不清明文缓存（§4.4）')

  // ── 2.4 触发规则：改了字 / 点 ✕ 都**不**自动查（§4.1 表格）───────────────
  // 缺陷：自动查的话用户改一个字就发一次请求，且分页器会跟着跳，用户根本
  // 说不清当前列表对应哪组条件。
  yes(!/@change=/.test(queryBlock), '★查询栏没有 @change（改条件不自动查）')
  yes(!/@clear=/.test(queryBlock), '★查询栏没有 @clear（点 ✕ 不自动查）')

  // ── 2.5 按钮高度走容器查询，不逐页写死 ──────────────────────────────────
  // 旧判据「不用 size="small"」升级成「高度由 theme.css 的分档给」：
  // L 32 / M 30 / XS 28，rail 收起导致内容宽度变化时也跟着换档。
  // ⚠️ 用 matchAll 收集**所有** ≤1199 / ≤559 档再拼接，不能只取第一块：
  //    theme.css 里同一个断点可以有多个 @container 块（.lg-grid 的列数档、
  //    按钮高度档是分开写的），只取第一块会漏 —— 实测踩到（第一块是
  //    .lg-grid 的列数，里面没有 height:30px，三条断言一起假红）。
  const blocksOf = (bp: string): string =>
    [...theme.matchAll(new RegExp(`@container mp-page \\(max-width: ${bp}\\)\\s*\\{([\\s\\S]*?)\\n\\}`, 'g'))]
      .map((m) => m[1] ?? '')
      .join('\n')
  const tierM = blocksOf('1199px')
  const tierXS = blocksOf('559px')
  yes(tierM !== '', '（前提）theme.css 有 M 档容器查询（≤1199px）')
  yes(/height:\s*30px/.test(tierM), '★M 档按钮降到 30px（跟着内容宽度走，不写死）')
  yes(/min-height:\s*30px/.test(tierM), '★M 档输入框同步降到 30px（与按钮同基线）')
  yes(tierXS !== '', '（前提）theme.css 有 XS 档容器查询（≤559px）')
  yes(/height:\s*28px/.test(tierXS), '★XS 档按钮 28px（触摸可点下限，不再继续缩）')
  // 表格滚动容器：宽表格横向滚、行多的表格纵向滚，而不是把整页顶高
  yes(/class="mp-sec mp-tbl-scroll"/.test(tpl), '★表格外包 .mp-tbl-scroll（窄屏横向滚，不被裁）')
  const tblScroll = /\.mp-tbl-scroll\s*\{([^}]*)\}/.exec(stripCss(theme))?.[1] ?? ''
  // ⚠️ 2026-10-10 起是 overflow:auto（x/y 都开），不再是只开 x：
  //   只开 x 的话，某一页数据多几行会把整张卡片顶高，五页高度不齐
  //   （实测调用日志 20 行时 907.8、全局变量 20 行时 1027.8，而资源库是 896）。
  yes(/overflow:\s*auto/.test(tblScroll),
     '★.mp-tbl-scroll 是 overflow:auto（横向滚宽表 + 纵向滚行多的表，不是 hidden）')
  yes(/flex:\s*1 1 auto/.test(tblScroll),
     '★表格区 flex 是 1 1 auto（shrink=1 才会被压回一屏内；0 会把卡片顶出视口）')
}

/* ===========================================================================
 * 2b) 「新建变量」的落点（两次搬家，意图不变）
 *   2026-10-10：从页头挪进筛选行（用户「新增变量丢在查询后面」）。
 *   2026-10-29：再从筛选行挪到**列表操作栏**（用户「查询栏只展示 2 个按钮」，
 *              同时把用户管理/资源库/项目列表三页统一成同一处置）。
 *   判据对象跟着搬家（queryBlock → barBlock），但每条意图一条不减：
 *   调 openDialog、canEdit 门禁、primary plain、plus 图标。
 * ========================================================================= */
console.log('\n== 2b) 「新建变量」落在列表操作栏 ==')
{
  const barBlock = mpSection(tpl, 'mp-bar')
  yes(barBlock !== '', '（前提）能定位到列表操作栏 .mp-bar')
  const createBtn = buttonWith(barBlock, 'projectVars.newVar')
  yes(createBtn !== '', '（前提）能在列表操作栏里定位到「新建变量」按钮')
  // ⚠️ 位置是这次改动的**全部内容**，必须断它确实落在操作栏里。
  //   只断「按钮存在」的话，挪回页头或查询栏照样绿。
  yes(!/projectVars\.newVar/.test(headerBlock), '★页头里已无「新建变量」')
  yes(!/projectVars\.newVar/.test(queryBlock), '★查询栏里也已无「新建变量」（只留 查询/重置）')
  // 查询栏只剩 查询 → 重置 两枚，且顺序不变
  const at = (key: string): number => queryBlock.indexOf(`t('${key}')`)
  const q = at('common.action.search'), r = at('projectVars.reset')
  yes(q > -1 && r > q, '★查询栏按钮顺序是 查询 → 重置')
  // 防误伤：三条数据通路一个都不能跟着搬家丢掉
  yes(/@click="openDialog\(\)"/.test(createBtn), '★「新建变量」仍调 openDialog()')
  // 2026-10-29：按钮搬进 .mp-bar-l 的 `<template v-if="canEdit">` 之后，
  // 门禁在那个 template 上，按钮自己不再重复写 v-if（重复写是冗余条件，
  // 会让后来者以为删掉外层 template 也安全）。两种写法都认。
  // ⚠️ 2026-10-30 修：原判据用 `lastIndexOf('<template v-if="canEdit">', createAt)`
  //   比 `lastIndexOf('</template>', createAt)` 的**位置**，而 createAt 是按钮文案
  //   的位置 —— 它必然在外层 template 之内，于是 gateAt < gateClosed 恒成立，
  //   这条断言在「门禁真的被删掉」时也照样红。改成从**按钮起点**往前找：
  //   若按钮被某个 `v-if="canEdit"` 的 template 包着，那么按钮起点与文案之间
  //   不可能出现 `<template v-if="canEdit">`（它在更前面），但**一定**能在
  //   按钮起点之前找到它、且比任何中间闭合的 </template> 更近。
  const btnAt = barBlock.indexOf("t('projectVars.newVar')")
  const gateAt = barBlock.lastIndexOf('<template v-if="canEdit">', btnAt)
  yes(/v-if="canEdit"/.test(createBtn) || gateAt > -1,
     '★仍受 canEdit 门禁（只读用户这一格不渲染：按钮自带 v-if 或在 canEdit template 内）')
  // 已改（2026-10-10 对抗审计 D 项）：small = 24px，与 32px 输入框不等高、基线错位 4px。
  //   三枚按钮现在同为 32px，与 logs/audit 对齐。
  yes(!/size="small"/.test(createBtn), '★「新建变量」不用 size="small"（与同行按钮同档 32px）')
  // ⚠️ 视觉档位要跟着改：原来在页头是唯一的 primary 实心按钮；现在同格里
  //   「查询」也是 primary，再来一枚实心 primary 就是两个主按钮抢焦点。
  //   所以它必须 plain（次级），而「查询」仍是实心。
  yes(/type="primary"\s+plain/.test(createBtn), '「新建变量」是 primary plain（不与「查询」抢主按钮）')
  yes(!/plain/.test(buttonWith(queryBlock, 'common.action.search')), '（对照）「查询」仍是实心 primary（它才是主动作）')
  yes(/openDialog/.test(code) && /<el-icon><plus \/><\/el-icon>/.test(createBtn),
     '（防误伤）openDialog 实现还在，且 plus 图标没丢')
}
/* ===========================================================================
 * 2d) 2026-10-13 三轮：值列「放大查看」—— 点值本身 + 共享 CodeExpandDialog
 *
 * 这一轮的三个变化（每一条都从缺陷来）：
 *   ① 值列的 el-tooltip 悬浮层废弃 → **点值本身**开放大窗口。悬浮层的毛病：
 *      多行值与 850 字符长值仍被 popper 的 max-width 截断、要看一眼先等 150ms。
 *   ② 弹窗从本地 el-dialog 换成共享 `<code-expand-dialog>`（与 BankOpDialog /
 *      DataBankDrawer 同一份实现）。width / append-to-body / textarea 只读 /
 *      页脚只有关闭 这些属性随之搬到 CodeExpandDialog 自己的测试里去守，
 *      这里只验「本页接对了」—— 否则同一条规格要在三处各抄一份。
 *   ③ 掩码 + 查看明文整套机制移除（用户要求全局变量直接显示明文），
 *      openExpand 不再先拉明文。
 * ========================================================================= */
console.log('\n== 2d) 值列「放大查看」（点值本身 + 共享弹窗）==')
{
  const cexp = tpl.indexOf('<code-expand-dialog')
  yes(cexp > -1, '★放大弹窗用共享的 code-expand-dialog（不是本地 el-dialog）')
  const seg = cexp < 0 ? '' : tpl.slice(cexp, tpl.indexOf('/>', cexp))
  yes(/v-model="expandVisible"/.test(seg), '（前提）可见性绑在 expandVisible 上')
  yes(/v-model:text="expandText"/.test(seg), '内容绑在 expandText 上')
  yes(/:title="expandTitle"/.test(seg), '标题绑在 expandTitle 上')
  yes(/\breadonly\b/.test(seg), '★只读（查看器不是编辑器）')
  yes(/format="json"/.test(seg), '★JSON 格式化（长值/多行值看得清）')
  yes(/storage-key=/.test(seg), '★记住自动换行偏好（跨会话一致）')

  // 点值本身即触发：那个 span 直接绑 openExpand，不再只靠操作列末尾那枚图标
  yes(/<span v-if="row\.value" class="vars-value vars-value-clickable"[\s\S]{0,120}@click="openExpand\(row\)"/.test(tpl),
     '★点值本身打开放大（vars-value-clickable + openExpand）')
  yes(/:title="t\('projectVars\.cellClickExpand'\)"/.test(tpl), '（前提）值单元格有「点击放大查看」提示')
  // ★ 调用计数钉死重复入口：值格 + 备注格共 2 处。审计 P2：只禁图标名会被
  //   「换个图标（如 Aim）+ 换个 i18n 键」的等价写法绕过（变异实测漏报），
  //   加回按钮必然多一处 openExpand(row 调用，计数即红。
  yes((tpl.match(/@click="openExpand\(row/g) ?? []).length === 2,
     '★openExpand 入口恰 2 处（值格 + 备注格），多一处=有人加回了放大按钮')

  // 掩码机制已整体移除：openExpand 直接用 row.value / row.description，不再拉明文
  const openExpand = fnBody('openExpand')
  yes(openExpand !== '', '（前提）定位 openExpand 函数体')
  yes(/expandText\.value = \(field === 'description' \? row\.description : row\.value\) \?\? ''/.test(openExpand),
     '★弹窗内容按字段取 row.value / row.description（列表本就是明文）')
  yes(!/ensurePlaintext/.test(openExpand), '★不再调 ensurePlaintext（掩码机制已移除）')
  yes(!/plainCache/.test(openExpand), '★不再依赖明文缓存')
  yes(/field === 'description'[\s\S]{0,120}projectVars\.expandNotesTitle/.test(openExpand)
    && /field === 'description'[\s\S]{0,120}projectVars\.expandTitle/.test(openExpand),
     '★值/备注两种放大共用 openExpand，标题按字段区分')
  yes(/expandVisible\.value = true/.test(openExpand), '（前提）openExpand 真的会开弹窗')

  // 备注列（2026-11-12 用户要求）：列表要能看到备注；长备注点文字放大；
  // 空备注显示 —（列位稳定）。备注列在操作列之前、更新时间之后。
  const notesCol = /t\('projectVars\.colNotes'\)[\s\S]{0,900}?<\/el-table-column>/.exec(tpl)?.[0] ?? ''
  yes(notesCol !== '', '（前提）能定位备注列整段')
  yes(/<span v-if="row\.description" class="vars-notes"[\s\S]{0,160}@click="openExpand\(row, 'description'\)"/.test(notesCol),
     '★点备注文字打开放大查看')
  yes(/v-else class="vars-empty">—/.test(notesCol), '★空备注显示 —（不是空白单元格）')
  yes(/\.vars-notes\s*\{[^}]*text-overflow:\s*ellipsis/.test(stripCss(style)),
     '★备注单元格单行截断（500 字备注不撑高表格行）')

  // 掩码从源头就不产生：列表请求一律 masked=false
  yes(!/masked:\s*true/.test(code), '★没有任何 masked=true（掩码机制已移除）')
  yes(/masked:\s*false/.test(code), '★列表请求带 masked=false')
  // 反面对照：整套明文机制不该以任何形式复活
  yes(!/revealedIds/.test(code), '★没有 revealedIds（揭示态状态量已删）')
  yes(!/plainCache/.test(code), '★没有 plainCache（明文缓存已删）')
  yes(!/revealingId/.test(code), '★没有 revealingId（查看按钮的 loading 已删）')
}

/* ===========================================================================
 * 3) 分页器（规格 §4.3）
 * ========================================================================= */
console.log('\n== 3) 分页器 ==')
{
  // 缺陷：没有分页时变量一多既筛不出来、也不知道总共多少条。
  yes(pagerBlock !== '', '★有 el-pagination')
  yes(pagerBlock !== '' && tpl.indexOf('<el-pagination') > tpl.indexOf('</el-table>'),
     '★分页器在表格下方（不是塞进表头/侧边）')
  // ⚠️ 四个绑定逐个断：少绑一个不会报编译错，只是那一项不跟着走。
  //   `:total` 漏了 → 分页器永远停在第 1 页；`:current-page` 漏了 → 删完最后一页
  //   停在空白页；`@current-change` 漏了 → 点了没反应。
  yes(/:total="total"/.test(pagerBlock), '★分页器绑 :total="total"')
  // ⚠️ 2026-10-10：`:page-size` 从常量 PAGE_SIZE 改成**状态** pageSize ——
  //    用户要求五页页脚一致，本页加了每页条数档位（后端 list_variables 本来
  //    就支持 page_size，前端 listVariables 也早就透传，只是此前刻意不接）。
  yes(/:page-size="pageSize"/.test(pagerBlock), '★分页器绑 :page-size="pageSize"（可切档，不是写死常量）')
  yes(/const pageSize = ref\(PAGE_SIZE\)/.test(code), '★pageSize 状态存在且默认 PAGE_SIZE(20)')
  yes(/:current-page="page"/.test(pagerBlock), '分页器绑 :current-page="page"')
  yes(/@current-change="onPageChange"/.test(pagerBlock), '分页器走 @current-change="onPageChange"')
  // 切档必须回第 1 页，且必须真的重新请求
  yes(/@size-change="onSizeChange"/.test(pagerBlock), '★分页器有 @size-change="onSizeChange"')
  const onSize = fnBody('onSizeChange')
  yes(onSize !== '', '（前提）能定位 onSizeChange 函数体')
  yes(/pageSize\.value = size/.test(onSize), '★onSizeChange 写回 pageSize')
  yes(/reload\(1\)/.test(onSize),
     '★切每页条数回第 1 页（否则原在第 5 页、20→200 后总页数只剩 1 页，用户看到莫名其妙的一页数据）')
  // reload 必须用 pageSize.value 而不是常量 PAGE_SIZE，否则切了档不生效
  const reloadFn = fnBody('reload')
  yes(/pageSize: size/.test(reloadFn) && /const size = pageSize\.value/.test(reloadFn),
     '★reload 用 pageSize.value 发请求（不是写死 PAGE_SIZE，否则切档是假动画）')
  yes(/Math\.ceil\(data\.total \/ size\)/.test(reloadFn),
     '★末页钳制也用 size（用常量会把总页数算错，翻页直接失灵）')
  // ⚠️ layout 里的 `total` 被**这次改动去掉**了：「共 N 条」现在由列表操作栏
  //   的 .mp-sel 承担（.mp-total 在 XS 档还会隐藏），分页器再显示一遍就是
  //   同一页两处计数。断死新 layout，防止有人把 total 加回来。
  eq(/layout="([^"]*)"/.exec(pagerBlock)?.[1] ?? '', 'prev, pager, next, sizes',
     '★layout 是 prev, pager, next, sizes（sizes 与其余四页一致；仍不带 total，计数在操作栏）')
  // ⚠️ 档位必须与其余三页逐字相同（[20, 50, 100, 200]）—— 五页页脚一致是这次
  //    改动的**全部内容**，某页偷偷少一档就又分裂了。
  eq(/:page-sizes="([^"]*)"/.exec(pagerBlock)?.[1] ?? '', '[20, 50, 100, 200]',
     '★档位是 [20, 50, 100, 200]（与调用日志/审计日志/用户管理逐字一致）')
  // 计数必须真的搬到了操作栏，而不是两边都没有
  yes(/<i18n-t keypath="projectVars\.countTotal" tag="span" class="mp-sel">/.test(tpl),
     '★「共 N 条」落在列表操作栏 .mp-sel 里（分页器不再重复显示）')

  // 状态与常量必须真的存在（模板引用了它们）
  yes(/const total = ref\(0\)/.test(code), '存在 total 状态')
  yes(/const page = ref\(1\)/.test(code), '存在 page 状态（从 1 起）')
  const impBlock = /import \{[\s\S]*?\} from '@\/api\/bank'/.exec(code)?.[0] ?? ''
  yes(impBlock !== '' && /\bPAGE_SIZE\b/.test(impBlock), 'PAGE_SIZE 从 @/api/bank 导入（页长单一真源）')
  yes(/\bMAX_PAGE\b/.test(impBlock), 'MAX_PAGE 从 @/api/bank 导入')

  const onPage = fnBody('onPageChange')
  yes(onPage !== '', '（前提）能定位 onPageChange 函数体')
  yes(/reload\(p\)/.test(onPage), '★切页落到 reload(p)')
  const reload = fnBody('reload')
  yes(reload !== '', '（前提）能定位 reload 函数体')
  // ⚠️ 钳页码必须是 `Math.min(Math.max(1, …), MAX_PAGE)` 这个整串：
  //   后端 page 上界 1_000_000，越界是 422 不是空集，前端不打这一钳就是白挨一次
  //   报错。缺 MAX_PAGE 那一半（只写 Math.max(1,…)）照样含 Math.min，照样绿。
  yes(/Math\.min\(Math\.max\(1, Math\.floor\(p\)\), MAX_PAGE\)/.test(reload),
     '★reload 把页码钳在 [1, MAX_PAGE]（越界是 422，不是空集）')
  yes(/page\.value = /.test(reload), 'reload 把实际生效的页码写回 page（分页器显示要与数据一致）')
  yes(/total\.value = data\.total/.test(reload), 'reload 用 data.total 驱动分页（不是 items.length）')
}

/* ===========================================================================
 * 5) api 层契约 + 第二个消费者（规格 §4 / §3.2）
 * ========================================================================= */
console.log('\n== 5) listVariables 的分页信封契约 ==')
{
  // 响应从 `BankVariable[]` 换成 `{items,total}`。若有人改回数组，
  // 页面侧把对象当数组用 → 表格空掉且**不报错**，是最难查的那种坏。
  const fnAt = api.indexOf('export function listVariables')
  yes(fnAt > -1, '（前提）定位得到 listVariables')
  const fn = api.slice(fnAt, api.indexOf('\n}\n', fnAt))
  yes(/api\.get<BankVariableList>/.test(fn), '★listVariables 返回类型是 BankVariableList（信封）')
  yes(!/api\.get<BankVariable\[\]>/.test(api), '★全文件不再有 BankVariable[] 的列表返回类型')
  yes(/export interface BankVariableList \{[\s\S]*?items: BankVariable\[\][\s\S]*?total: number/.test(api),
     '★BankVariableList 是 {items,total}（与后端 VariablePage 同形）')

  // 查询条件与 query 参数逐个钉。⚠️ `page_size` 是**下划线**：写 `pageSize`
  //   会被后端当未知参数忽略 → 每页都回 20 条、第 2 页与第 1 页内容相同。
  yes(/query: VariableListQuery = \{\}/.test(fn), '入参是对象 query（不是位置参数）')
  yes(/page\?: number/.test(api) && /keyword\?: string/.test(api),
     'VariableListQuery 含 page / keyword')
  yes(/page_size: pageSize/.test(fn), '★query 参数名是下划线 page_size（写成驼峰会静默失效）')
  yes(/page,/.test(fn) && /keyword: keyword \|\| undefined/.test(fn),
     '★page 与 keyword 都发出去（空 keyword 不发，见 api 注释）')
  yes(/masked: masked \? true : undefined/.test(fn), '★masked 只在为真时发（false 与不传等价）')
  yes(/silent,/.test(fn), 'silent 透传给 axios 封装（调用方自己提示 403）')
  eq(/export const PAGE_SIZE = (\d+)/.exec(api)?.[1] ?? '', '20', 'PAGE_SIZE = 20（与后端默认页长一致）')
  eq(/export const MAX_PAGE = ([\d_]+)/.exec(api)?.[1]?.replace(/_/g, '') ?? '', '1000000',
     'MAX_PAGE = 1_000_000（与后端 pagination.MAX_PAGE 一致）')
  eq(/export const MAX_PAGE_SIZE = (\d+)/.exec(api)?.[1] ?? '', '200', 'MAX_PAGE_SIZE = 200（后端 page_size 上界）')

  // ★ 第二个消费者：规格 §3.2 只点了 ProjectVarsView，实际 DataBankDrawer
  //   （变量 Tab）也调这个端点。它不改就会把信封当数组用 → 抽屉变量表整片空。
  yes(/listVariables\(/.test(drawer), '（前提）DataBankDrawer 也消费 listVariables')
  yes(/vars\.data\.items/.test(drawer), '★DataBankDrawer 读 .data.items（信封）而不是整个 .data')
  // 2026-10-13：抽屉从"一次拉满"改成**服务端分页 + 服务端筛选**（与全局变量页
  // 同一套口径）—— 变量数上千时一次拉满会把抽屉打开拖到几秒。断言跟着改：
  // 分页与筛选参数必须真的出现在调用里，退化成前端筛选就等于把全表拉回来。
  yes(/listVariables\(props\.projectId, \{[\s\S]{0,240}page: varPage\.value[\s\S]{0,240}pageSize: varPageSize\.value/.test(drawer),
     '★抽屉按服务端分页取（page/pageSize 走后端，不是一次拉满）')
  yes(/keyword: varKeyword\.value\.trim\(\)/.test(drawer) && /source: varSourceFilter\.value/.test(drawer),
     '★抽屉的关键字/来源筛选也走后端（勿前端筛分页）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
