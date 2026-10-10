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
 * 取带 `<span>文案</span>` 的那个 `el-button` **整段**。
 *
 * ⚠️ 不能写成 `/<el-button[\s\S]*?<span>查询<\/span>[\s\S]*?<\/el-button>/`：
 *   那条正则会从文件里**最早**那个 `<el-button`（页头的「新建变量」）起匹配，
 *   把两个按钮一起吞进去 —— 于是「查询按钮掉了 @click」这种变异照样绿。
 *   所以先定位文案，再向前找最近的 `<el-button`。
 */
const buttonWith = (src: string, label: string): string => {
  const at = src.indexOf(`<span>${label}</span>`)
  if (at < 0) return ''
  const openAt = src.lastIndexOf('<el-button', at)
  const end = src.indexOf('</el-button>', at)
  return openAt < 0 || end < 0 ? '' : src.slice(openAt, end + '</el-button>'.length)
}

const headerBlock = blockAround(tpl, /<header\b[^>]*class="page-header"[^>]*>/, '</header>')
// ⚠️ 二轮起筛选行是 `class="page-filters vars-filters"`（页面私有类覆盖轨宽，
//   见第 2 组）—— 正则必须断 `class="page-filters` 这个**前缀**而不是
//   `class="page-filters"`，否则定位直接落空，后面 20 条断言会一起变成
//   「（前提）拿不到块」的假红，看不出到底哪条变了。
const filtersBlock = blockAround(tpl, /<el-form\b[^>]*class="page-filters[^"]*"[^>]*>/, '</el-form>')
const pagerBlock = (() => {
  const m = /<el-pagination\b[\s\S]*?\/>/.exec(tpl)
  return m === null ? '' : m[0]
})()
const searchInput = (() => {
  const m = /<el-input\b[^>]*v-model="keyword"[\s\S]*?\/>/.exec(filtersBlock)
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
console.log('\n== 1) 页头：删「刷新」+ 换全局类 + 上下堆叠 ==')
{
  // ── 1.1 「刷新」按钮消失 ──────────────────────────────────────────────────
  // 缺陷：刷新按钮与「查询」重复，且它拉的是**未筛选的全量** —— 用户筛完变量名
  // 点一下刷新，筛选条件还在、列表却换成服务端的第一页，看起来像「筛选失效」。
  // ★ 判据扫剥掉注释后的模板：页头注释里写了「页头没有『刷新』按钮」。
  yes(headerBlock !== '', '（前提）能定位到 `<header class="page-header">` 整段')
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
  yes(/:loading="loading"/.test(buttonWith(tpl, '查询')), '「查询」按钮带 :loading="loading"')

  // ── 1.2 全局类 + 上下堆叠 ─────────────────────────────────────────────────
  yes(/<h1 class="page-title">全局变量<\/h1>/.test(headerBlock), '标题用 <h1 class="page-title">')
  yes(/<p class="page-subtitle">/.test(headerBlock), '副标题用 <p class="page-subtitle">')
  // 副标题文案逐字钉：它是「变量名怎么引用 / 值是掩码」的唯一说明，
  // 改版时被顺手删掉的话，用户不知道值为什么是 `abc***`。
  yes(/模板用 \$\{vars\.project\.名\} 引用，值掩码显示<\/p>/.test(headerBlock),
     '★副标题文案逐字未变（引用方式与掩码口径是本页唯一的说明）')
  // ⚠️ 上下堆叠要断「结构」，不能只断「两个 class 都在」：把两行塞回
  //   `.vars-title-row` 那个 flex 容器里（同一行 baseline 并排）也照样含这两个 class。
  //   所以断 h1 之后紧跟 p、中间没有别的标签 —— 即两个块级元素同父级依次排列。
  yes(/<h1 class="page-title">[\s\S]{0,40}?<\/h1>\s*<p class="page-subtitle">/.test(headerBlock),
     '★标题与副标题是上下堆叠（`</h1>` 后紧跟 `<p>`，中间没有并排容器）')
  yes(!/vars-title-row/.test(stripAll(view)), '★旧的并排容器 vars-title-row 已删')

  // ── 1.3 `.vars-actions` 整个消失（2026-10-10 二轮：按钮挪进筛选行）───────
  // ⚠️ 扫**剥掉注释后**的源码：模板里留了「它已挪进筛选行」的说明注释，
  //   全文匹配会把那段说明判成残留（恒红的假缺陷）。
  yes(!/vars-actions/.test(stripAll(view)),
     '★.vars-actions 连模板带样式彻底消失（页头不再有按钮组）')
  yes(/<span>新建变量<\/span>/.test(tpl), '（防误伤）「新建变量」按钮本身还在（只是换了位置）')

  // ── 1.4 旧四类删干净（§2 明确要求）────────────────────────────────────────
  for (const cls of ['vars-head', 'vars-title', 'vars-hint']) {
    yes(!new RegExp(cls).test(stripAll(view)), `★旧类 ${cls} 已彻底消失（定义与用法都没有）`)
  }
  // ⚠️ 定义式判据（`.page-title {`）与用法式（`class="page-title"`）要分开：
  //   本页**不许自带定义**，但**必须**在用全局类。
  yes(!new RegExp('\\.page-title\\s*[,{]').test(stripAll(view)), '本页没有自带 .page-title 定义')
  yes(!new RegExp('\\.page-subtitle\\s*[,{]').test(stripAll(view)), '本页没有自带 .page-subtitle 定义')
  yes(!new RegExp('\\.page-header\\s*[,{]').test(stripAll(view)), '本页没有自带 .page-header 定义')
  for (const cls of ['vars-value', 'vars-empty', 'vars-ops', 'vars-op', 'vars-page-bar']) {
    yes(new RegExp(`\\.${cls}\\b`).test(stripAll(style)), `（回归）页面专属的 .${cls} 样式还在`)
  }
}

/* ===========================================================================
 * 2) 筛选行（规格 §4.1）
 * ========================================================================= */
console.log('\n== 2) 筛选行：变量名 + 查询/重置 ==')
{
  yes(filtersBlock !== '', '（前提）能定位到筛选行 el-form 整段')
  yes(/<el-form\b[^>]*:inline="true"[^>]*>/.test(filtersBlock), '筛选行是 el-form :inline')
  yes(/class="page-filters[^"]*"/.test(filtersBlock), '★筛选行用全局 class="page-filters"（不在本页自定义栅格）')

  // ── 2.1 变量名框（2026-10-10 二轮起**带 label**，照 LogListView:23）──────
  // ⚠️ 规格 §4.1 原文是「只有一个筛选项，不用 label」，二轮按用户要求推翻：
  //   资源库页三个筛选项都只有 placeholder，与调用日志页（7 个筛选项、每个都
  //   带 label）并排时一眼就是两套写法。label 吃掉 72px，代价是轨宽要同步让位
  //   —— 下面 2.5 把那一条也钉住，否则 label 加了而输入框被压扁。
  yes(searchInput !== '', '（前提）能定位到绑 keyword 的那个 el-input')
  yes(/placeholder="搜索变量名"/.test(searchInput), '变量名框 placeholder 是「搜索变量名」')
  yes(/clearable/.test(searchInput), '变量名框可清空')
  yes(/class="page-filter-input"/.test(searchInput), '变量名框用全局 class="page-filter-input"')
  // ★ Enter 快捷键：§4.1 的触发规则表里明确保留
  yes(/@keyup\.enter="onQuery\(\)"/.test(searchInput), '★Enter 仍触发查询（快捷键不许被改版顺手删掉）')
  // ⚠️ label 绑在这个 el-form-item 上（不是整个 form 或别的项）——断「整块里
  //   至少有一个 label=」的话，把它挪到「重置」那项上照样绿，而那毫无意义。
  const varNameItem = (() => {
    const at = filtersBlock.indexOf('v-model="keyword"')
    if (at < 0) return ''
    const open = filtersBlock.lastIndexOf('<el-form-item', at)
    return open < 0 ? '' : filtersBlock.slice(open, at)
  })()
  yes(/<el-form-item[^>]*label="变量名"/.test(varNameItem),
     '★变量名框所在的 el-form-item 带 label="变量名"（不是绑在别的项上）')
  // label-width 逐字钉 72px：LogListView:23 与 theme.css 的标签位都是 72，
  // 差一个数两页的筛选项就左边缘对不齐（这是本页照抄它的全部意义）。
  yes(/<el-form\b[^>]*label-width="72px"/.test(filtersBlock),
     '★筛选行 label-width="72px"（与调用日志页同一标签位）')

  // ── 2.2 「查询」按钮 ─────────────────────────────────────────────────────
  const queryBtn = buttonWith(filtersBlock, '查询')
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
  const resetBtn = buttonWith(filtersBlock, '重置')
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
  yes(!/@change=/.test(filtersBlock), '★筛选行没有 @change（改条件不自动查）')
  yes(!/@clear=/.test(filtersBlock), '★筛选行没有 @clear（点 ✕ 不自动查）')
  yes(/@submit\.prevent/.test(filtersBlock), 'form 带 @submit.prevent（回车不触发页面刷新/跳走）')

  // ── 2.5 栅格来自全局（§2「本页不新增任何样式约定」）──────────────────────
  yes(!/\.page-filters\s*[,{]/.test(stripAll(view)), '★本页没有自带 .page-filters 定义（负向守卫）')
  yes(!/\.page-filter-input\s*[,{]/.test(stripAll(view)), '★本页没有自带 .page-filter-input 定义')
  const globalFilters = /\.page-filters\s*\{([^}]*)\}/.exec(stripTpl(theme))?.[1] ?? ''
  yes(/display:\s*grid/.test(globalFilters), '（前提）theme.css 的 .page-filters 是 grid')
  yes(/grid-template-columns:\s*repeat\(auto-fit,\s*minmax\(min\(200px,\s*100%\),\s*1fr\)\)/.test(globalFilters),
     '★全局栅格仍是 auto-fit minmax(min(200px,100%),1fr)（资源库页无 label，不许被本页带偏）')
  // ⚠️ 二轮加 label 之后，全局那个 200px 最小轨宽对本页**不够**了：
  //   200 减去 72px 的 label，输入框只剩 128px（LogListView 的注释里为这件事
  //   把自己的最小轨宽定成 240 = 72 + 170）。所以本页用页面私有的
  //   `.vars-filters` 抬到 272 = 200 + 72 —— 但**只能抬本页**：
  //   资源库页三个筛选项都没有 label，跟着抬就凭空多出 72px 的空列。
  const varsFilters = /\.vars-filters\s*\{([^}]*)\}/.exec(stripAll(view))?.[1] ?? ''
  yes(varsFilters !== '', '（前提）本页用页面私有的 .vars-filters 覆盖轨宽（不改全局定义）')
  yes(/grid-template-columns:\s*repeat\(auto-fit,\s*minmax\(min\(272px,\s*100%\),\s*1fr\)\)/.test(varsFilters),
     '★轨宽抬到 272px = 全局 200 + label 72（否则输入框被压到 128px）')
  // 覆盖必须挂在**模板真的带上**的那个类上，否则写了也不生效（静默）。
  yes(/class="page-filters vars-filters"/.test(filtersBlock),
     '★筛选行同时带 page-filters 与 vars-filters（覆盖才落得到元素上）')
  eq((stripAll(view).match(/grid-template-columns/g) ?? []).length, 1,
     '（对照）本页只有这一处 grid-template-columns（没有另起一套栅格）')

  // ⚠️ 加了 label 之后还有第二处要补：动作区**自己没有 label**，却和带 label 的
  //   筛选项排在同一片栅格里。不给它补 72px 空标签位，按钮的左边缘会比那一列
  //   上方的输入框往左突出一截 —— 正是 LogListView 注释里记的那个锯齿。
  //   wrap 是配套的：三枚按钮合计约 280px > 最窄轨的 200px 内容宽，装不下时
  //   在动作区**内部**折行，而不是撑破栅格。
  const actionsContent = /\.filter-actions\s*:deep\(\.el-form-item__content\)\s*\{([^}]*)\}/.exec(style)?.[1] ?? ''
  yes(actionsContent !== '', '（前提）动作区有 :deep(.el-form-item__content) 规则（补 label 位用）')
  yes(/padding-left:\s*72px/.test(actionsContent),
     '★动作区补 72px 空标签位（按钮与各列输入框左边缘对齐成一条竖线）')
  yes(/flex-wrap:\s*wrap/.test(actionsContent),
     '★动作区内部允许折行（最窄轨装不下三枚按钮时不撑破栅格）')
  yes(/gap:\s*12px/.test(actionsContent), '按钮间距统一走 gap（不叠加 EP 相邻外边距）')
}

/* ===========================================================================
 * 2b) 2026-10-10 二轮：「新建变量」从页头挪进筛选行，排在「重置」之后
 * ========================================================================= */
console.log('\n== 2b) 「新建变量」挪进筛选行 ==')
{
  const createBtn = buttonWith(filtersBlock, '新建变量')
  yes(createBtn !== '', '（前提）能在筛选行里定位到「新建变量」按钮')
  // ⚠️ 位置是这次改动的**全部内容**，必须断它确实落在筛选行里而不是页头。
  //   只断「按钮存在」的话，挪回页头照样绿。
  yes(!/新建变量/.test(headerBlock), '★页头里已无「新建变量」（它搬进筛选行了）')
  // 顺序：用户原话「新增变量丢在查询后面」→ 紧跟「查询」「重置」之后。
  //   ⚠️ 断的是**下标顺序**，不是「三枚按钮都在」——三枚都在但排成
  //   「新建 / 查询 / 重置」同样不合要求。
  const at = (label: string): number => filtersBlock.indexOf(`<span>${label}</span>`)
  const q = at('查询'), r = at('重置'), c = at('新建变量')
  yes(q > -1 && r > q && c > r, '★顺序是 查询 → 重置 → 新建变量（紧跟在「重置」之后）')
  // 防误伤：三条数据通路一个都不能跟着搬家丢掉
  yes(/@click="openDialog\(\)"/.test(createBtn), '★「新建变量」仍调 openDialog()')
  yes(/v-if="canEdit"/.test(createBtn), '★仍受 canEdit 门禁（只读用户这一格不渲染）')
  // 已改（2026-10-10 对抗审计 D 项）：small = 24px，与 32px 输入框不等高、基线错位 4px。
  //   三枚按钮现在同为 32px，与 logs/audit 对齐。
  yes(!/size="small"/.test(createBtn), '★「新建变量」不用 size="small"（与同行按钮同档 32px）')
  // ⚠️ 视觉档位要跟着改：原来在页头是唯一的 primary 实心按钮；现在同格里
  //   「查询」也是 primary，再来一枚实心 primary 就是两个主按钮抢焦点。
  //   所以它必须 plain（次级），而「查询」仍是实心。
  yes(/type="primary"\s+plain/.test(createBtn), '「新建变量」是 primary plain（不与「查询」抢主按钮）')
  yes(!/plain/.test(buttonWith(filtersBlock, '查询')), '（对照）「查询」仍是实心 primary（它才是主动作）')
  yes(/openDialog/.test(code) && /<el-icon><plus \/><\/el-icon>/.test(createBtn),
     '（防误伤）openDialog 实现还在，且 plus 图标没丢')
}

/* ===========================================================================
 * 2c) 2026-10-10 二轮：值列「查看/隐藏」改图标式
 * ========================================================================= */
console.log('\n== 2c) 值列查看/隐藏改图标 ==')
{
  // 缺陷：原来两枚 60px 宽的**文字**按钮（「查看」/「隐藏」）挤在值后面，
  //   值本身只剩几十像素，一行的变量值根本看不完 —— 而这页的主内容就是值。
  yes(!/\{\{ revealedIds\.has\(row\.id\) \? '隐藏' : '查看' \}\}/.test(stripAll(view)),
     '★值列不再是「查看/隐藏」文字按钮')
  // 三枚图标存在性（运行时 vue-tsc 会因未定义变量报错，但那是另一道闸；
  //   这里断的是「图标真的从 @element-plus/icons-vue 导入了」，
  //   防的是有人写了个同名本地组件、形状对了来源错了）
  const icons = /import \{([^}]*)\} from '@element-plus\/icons-vue'/.exec(code)?.[1] ?? ''
  for (const name of ['View', 'Hide', 'FullScreen']) {
    yes(new RegExp(`\\b${name}\\b`).test(icons), `（前提）${name} 图标从 @element-plus/icons-vue 导入`)
  }
  // ⚠️ 两态必须都真的用上：只绑 `:icon="View"` 的话，点了永远看不到变化
  //   （用户不知道现在是明文还是掩码）。断的是**完整三元表达式**，
  //   `Hide` 出现在 import 里就够了 —— 那只是「导入了没用」。
  yes(/:icon="revealedIds\.has\(row\.id\) \? Hide : View"/.test(tpl),
     '★查看/隐藏两态由 revealedIds 驱动（三元绑定，不是死的 View）')
  // tooltip 文案要跟着变（按钮已没有文字，文案是唯一的解释）
  yes(/:content="revealedIds\.has\(row\.id\) \? '隐藏明文' : '查看明文'"/.test(tpl),
     '★tooltip 文案跟着两态变（图标按钮的唯一文字说明）')
  // ⛶ 的 tooltip 文案**故意**是「放大查看」而不是照抄 BankOpDialog 的「放大编辑」：
  //   那边能改能存，这边是只读查看器（textarea readonly + 页脚只有关闭）。
  //   写「编辑」会让人以为进去能改且改完能存，而改动静默丢失。
  //   断死它是为了让「为什么与参照物不一样」有据可查，而不是被当成抄漏了。
  yes(/<el-tooltip content="放大查看"/.test(tpl), '★⛶ 的 tooltip 文案是「放大查看」（只读，不是「放大编辑」）')
  yes(!/content="放大编辑"/.test(tpl), '（对照）本页没有「放大编辑」文案（会误导成可改可存）')
  // ⚠️★★ 本组最承重的一条：**disabled 的按钮不派发 mouseenter，tooltip 会
  //   失灵**。拉明文是一次成员权限请求 + 翻页扫描，可能几百毫秒，这段时间里
  //   没有 tooltip 就是一个「灰着、没有解释、也点不动」的按钮。先例：
  //   BankOpDialog:168 有同样的 <span> 包裹 + 注释。
  //   断的是「tooltip 与按钮之间隔着一层 <span>」这个**结构**，
  //   只断「模板里有 <span>」的话，把 span 挪到 tooltip 外面照样绿。
  const revealTip = /<el-tooltip[^>]*:content="revealedIds[\s\S]*?<\/el-tooltip>/.exec(tpl)?.[0] ?? ''
  yes(revealTip !== '', '（前提）能定位到查看/隐藏那个 tooltip')
  yes(/<el-tooltip[^>]*>\s*<span[^>]*>\s*<el-button/.test(revealTip),
     '★★tooltip 与按钮之间隔着 <span>（disabled 时 tooltip 才不会失灵）')
  // ⚠️ 这枚按钮是**自闭合**写法（`:icon` 走 prop，里面没有插槽内容），
  //   所以要断 `/>` 而不是 `</el-button>` —— 断成后者会恒红，而且会让人
  //   误以为是「span 包错了层级」。
  yes(/<el-button[\s\S]*?class="vars-op-btn"[\s\S]*?\/>/.test(revealTip),
     '（前提）span 里是那枚自闭合的 .vars-op-btn')
  // 反面对照：样式不能丢。图标按钮靠 .vars-op-btn 拉回 30×30 方块
  //   （EP 的 link 按钮自带 padding:2px/height:auto），删了就变成一小坨。
  const opBtn = /\.vars-op-btn\.el-button\.is-link\s*\{([^}]*)\}/.exec(style)?.[1] ?? ''
  yes(opBtn !== '', '（前提）定位得到 .vars-op-btn.el-button.is-link 的样式')
  yes(/width:\s*30px/.test(opBtn) && /height:\s*30px/.test(opBtn),
     '★图标按钮是 30×30 方块（与操作列 .vars-op 同规格）')
  yes(/margin-left:\s*0/.test(opBtn), '★归零 EP 相邻按钮的 margin-left（间距交给父容器 gap）')
  // 操作列的原生图标按钮不能被这次改动静默打掉
  for (const cls of ['vars-ops', 'vars-op', 'vars-value', 'vars-empty', 'vars-page-bar', 'vars-op-wrap']) {
    yes(new RegExp(`\\.${cls}\\b`).test(stripAll(style)), `（回归）页面专属的 .${cls} 样式还在`)
  }
}

/* ===========================================================================
 * 2d) 2026-10-10 二轮：超长值 → 放大弹窗
 * ========================================================================= */
console.log('\n== 2d) 值列「放大查看」弹窗 ==')
{
  // ⚠️ 取弹窗整段时**不能**写 `/<el-dialog[\s\S]*?v-model="expandVisible"…/`：
  //   模板里有两个 el-dialog，那条正则会从**编辑弹窗**的 <el-dialog 起匹配、
  //   一路吞到放大弹窗的 </el-dialog> —— 于是编辑弹窗页脚里的「保存」被算进
  //   放大弹窗，「页脚只有关闭」这条就永远红。改成「先定位 model，再往回找
  //   最近的那个 <el-dialog>」。
  const expandAt = tpl.indexOf('v-model="expandVisible"')
  const expandOpen = expandAt < 0 ? -1 : tpl.lastIndexOf('<el-dialog', expandAt)
  const expandClose = expandOpen < 0 ? -1 : tpl.indexOf('</el-dialog>', expandAt)
  const dialog = expandOpen < 0 || expandClose < 0
    ? ''
    : tpl.slice(expandOpen, expandClose + '</el-dialog>'.length)
  yes(dialog !== '', '（前提）能定位到放大弹窗整段（不是从上一个 el-dialog 起吞）')
  // 规格照抄 BankOpDialog 的放大编辑（那是个 80% 宽、append-to-body、
  // 点遮罩不关的弹窗）—— 这三条断掉任意一条都不是「照着做」而是「看着像」
  yes(/width="80%"/.test(dialog), '★放大弹窗 width="80%"（与 BankOpDialog 的放大编辑同宽）')
  yes(/append-to-body/.test(dialog), '★append-to-body（不嵌在页面的 overflow 里被裁）')
  yes(/:close-on-click-modal="false"/.test(dialog), '★点遮罩不关闭（长内容容易误触）')
  // 只读：它是查看器不是编辑器。写不进去的东西就不该长得像能编辑 ——
  //   绑了 v-model 而没有校验，用户改完点「关闭」，改动静默丢失。
  const ta = /<textarea[\s\S]*?\/>/.exec(dialog)?.[0] ?? ''
  yes(ta !== '', '（前提）能定位到弹窗里的 textarea')
  yes(/\breadonly\b/.test(ta), '★textarea 是只读的（没有 v-model 可写）')
  yes(!/v-model/.test(ta), '★textarea 不绑 v-model（只读查看器不该接受写入）')
  // 暗色代码框走**全局** `.op-code-input`（BankOpDialog 的 scoped 副本已删）
  yes(/class="op-code-input/.test(ta), '★用全局 .op-code-input（本地副本已删，复用全局定义）')
  // 页脚只放「关闭」：没有「保存」是因为没有可保存的东西（只读）
  const footer = /<template #footer>[\s\S]*?<\/template>/.exec(dialog)?.[0] ?? ''
  yes(/关闭/.test(footer) && !/保存/.test(footer), '★页脚只有「关闭」，没有保存（只读）')

  // ⚠️★ 语义核心：**没点过「查看」时点放大要先拉明文**。掩码串（abc***）
  //   放大是没意义的 —— 弹窗里就是一串星号，用户会以为变量本身就是这个值。
  //   顺序即语义：先 ensurePlaintext 再开弹窗；反了就等于给用户看掩码。
  const openExpand = fnBody('openExpand')
  yes(openExpand !== '', '（前提）能定位 openExpand 函数体')
  const ensureAt = openExpand.indexOf('ensurePlaintext(row)')
  const openAt = openExpand.indexOf('expandVisible.value = true')
  yes(ensureAt > -1, '★openExpand 会调 ensurePlaintext（没查看过就先拉明文）')
  yes(openAt > -1, '（前提）openExpand 真的会开弹窗')
  yes(ensureAt > -1 && ensureAt < openAt, '★★先 ensurePlaintext 再开弹窗（反了就是给用户看掩码）')
  // 取不到明文（403）时不弹窗：弹一个空的框只会让人以为「这个变量没有值」
  yes(/if \(!\(await ensurePlaintext\(row\)\)\) return/.test(openExpand),
     '★取不到明文就不弹窗（错误提示由 ensurePlaintext 给，不重复弹空窗）')
  // 弹窗内容必须来自明文缓存，不是 row.value（那是掩码）
  yes(/plainCache\.value\[row\.id\]/.test(openExpand), '★弹窗内容取自明文缓存（不是掩码 row.value）')
  yes(/expandTitle\.value = /.test(openExpand), '弹窗标题带上变量名（多行值没有标题就不知道是谁）')
  // 状态量必须真的存在（模板引用了它们）
  yes(/const expandVisible = ref\(false\)/.test(code), '存在 expandVisible 状态')
  yes(/const expandText = ref\(''\)/.test(code), '存在 expandText 状态')
  yes(/const expandingId = ref<number \| null>\(null\)/.test(code), '存在 expandingId（⛶ 的 loading 态）')
  // ⚠️ 反面对照：loading 态不能与「查看」共用一个 id —— 两枚按钮可能同时在飞
  //   （用户连点），共用会让 ⛶ 的转圈提前消失，看起来像「没反应就开了」。
  yes(/const revealingId = ref<number \| null>\(null\)/.test(code) &&
      /const expandingId = ref<number \| null>\(null\)/.test(code),
     '（对照）revealingId 与 expandingId 是两个独立状态（不共用一个 loading）')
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
  yes(/:page-size="PAGE_SIZE"/.test(pagerBlock), '分页器绑 :page-size="PAGE_SIZE"')
  yes(/:current-page="page"/.test(pagerBlock), '分页器绑 :current-page="page"')
  yes(/@current-change="onPageChange"/.test(pagerBlock), '分页器走 @current-change="onPageChange"')
  eq(/layout="([^"]*)"/.exec(pagerBlock)?.[1] ?? '', 'prev, pager, next, total',
     '★layout 与资源库页逐字一致（prev, pager, next, total）')
  yes(!/sizes/.test(pagerBlock), '★layout 不含 sizes（页长固定 20，变量量级不需要改档）')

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
 * 4) 明文 / 掩码的跨页取舍（规格 §4.4）
 * ========================================================================= */
console.log('\n== 4) 明文缓存的跨页取舍 ==')
{
  const reload = fnBody('reload')
  // ⚠️ 这两条是本组最承重的：切页/查询/重置若顺手把缓存清了，用户在第 1 页点
  //   「查看」，去第 2 页再回来就被迫重新拉一次明文（一次成员权限请求 + 一次
  //   loading 闪烁），而 `reload` 是切页/查询/重置/保存后**共用**的那一条路径。
  yes(!/revealedIds\.value = new Set\(\)/.test(reload),
     '★reload 不再整体重建 revealedIds（切页不该丢明文）')
  yes(!/plainCache\.value = \{\}/.test(reload),
     '★reload 不再整体清空 plainCache（切页不该丢明文）')
  yes(!/clearPlaintext\(/.test(reload), '★reload 不调 clearPlaintext（否则又是一网打尽）')
  const onPage = fnBody('onPageChange')
  yes(!/clearPlaintext\(/.test(onPage) && !/revealedIds/.test(onPage) &&
      !/plainCache/.test(onPage), '★onPageChange 不碰明文缓存')

  // 反面对照：**换项目必须清**。明文缓存按 id 存，两个项目的变量 id 会撞车，
  // 不清就会出现「在新项目里看到上一个项目的变量明文」——那是泄漏。
  yes(/function clearPlaintext\(/.test(code), '（前提）有 clearPlaintext 这个显式清理口')
  // 取整段 watch(...) 调用：正则里写死 `\n})` 会因为闭包结尾是 `  },\n)` 而落空，
  // 而落空时 watchBody === ''，后面两条判据就成了假绿。
  const watchAt = code.indexOf('watch(')
  const watchEnd = code.indexOf('\n)\n', watchAt)
  const watchBody = watchAt > -1 && watchEnd > -1 ? code.slice(watchAt, watchEnd) : ''
  yes(watchBody !== '', '（前提）能定位切项目的 watch 回调')
  yes(/route\.params\.id/.test(watchBody), 'watch 监听的是 route.params.id（切项目）')
  yes(/clearPlaintext\(\)/.test(watchBody), '★换项目时清空明文缓存（id 会撞车，不清就是泄漏）')

  // 值变了 → 旧明文是脏的，按 id 精确作废
  const onSave = fnBody('onSave')
  yes(/revealedIds\.value\.delete\(f\.id\)/.test(onSave), '编辑保存后作废该行的明文展示态')
  yes(/delete plainCache\.value\[f\.id\]/.test(onSave), '编辑保存后删掉该行的明文缓存')
  const onDelete = fnBody('onDelete')
  yes(/revealedIds\.value\.delete\(row\.id\)/.test(onDelete), '删除后作废该行的明文展示态')
  yes(/delete plainCache\.value\[row\.id\]/.test(onDelete), '删除后删掉该行的明文缓存')

  // ── 值列默认 masked=true；「查看」与「编辑」走明文 ────────────────────────
  // ⚠️ 断「每一次调用都带 masked: true」而不是「含 masked: true」：
  //   reload 里有多处 listVariables 调用（主请求 + 删完最后一页的回退请求），
  //   只断「含」的话，主请求被去掉而回退请求还留着就照样绿 —— 而用户看到的
  //   恰恰就是主请求那一屏明文（复审实测该变异 ESCAPED，已收紧）。
  const reloadCalls = (reload.match(/listVariables\(/g) ?? []).length
  const maskedCalls = (reload.match(/masked: true/g) ?? []).length
  yes(reloadCalls >= 1, '（前提）reload 里至少有一次列表请求')
  eq(maskedCalls, reloadCalls, '★reload 里每一次列表请求都带 masked: true（值列显示掩码）')
  const ensure = fnBody('ensurePlaintext')
  yes(ensure !== '', '（前提）能定位 ensurePlaintext 函数体')
  yes(/masked: false/.test(ensure), '拉明文时显式 masked=false')
  yes(/silent: true/.test(ensure), '拉明文 silent（403 只由页面提示一次，不与全局拦截器重复）')
  // ⚠️ 列表端点已分页：只取第 1 页的话，第 3 页的变量会被判成「取不到明文」，
  //   用户点「编辑」直接打不开弹窗（而且提示是"请刷新后重试"，极具误导性）。
  yes(/(for|while)/.test(ensure), '★ensurePlaintext 会翻页找目标行（分页之后不能只取第一页）')
  // ⚠️ 光断「有循环」太松：`for (…) { if (p > 1) break; … }` 也是循环，
  //   却只取第 1 页（复审实测该变异 ESCAPED）。所以再钉两件事：
  //   请求里用的是**循环变量** p；整个循环**只有 total 判据这一个出口**
  //   （提前 break 就等于把翻页砍掉了）。
  yes(/page: p,/.test(ensure), '★请求用的是循环变量 p（写死 page: 1 等于没翻页）')
  eq((ensure.match(/\bbreak\b/g) ?? []).length, 1,
     '★ensurePlaintext 只有一个出口（total 判据那个 break），没有提前 break')
  yes(/pageSize: MAX_PAGE_SIZE/.test(ensure), '★翻页时按 page_size 上界一次拉满（少发请求）')
  yes(/data\.total/.test(ensure), '★ensurePlaintext 拿 total 判断「翻完了还没有」而不是死循环')
  // ⚡ 补强（对抗审计 S2）：上面三条子判据在「只跑一次、p 恒为 1」的
  //   退化循环（`for (let p = 1; p < 2; p++)`）里**全部成立** —— 实测 118 条断言全绿。
  //   真实后果：变量超过 page_size(200) 时，第 2 页及之后的变量点「查看」/「编辑」
  //   必然失败。因此直接钉循环头整串 + 禁止出现任何上界。
  yes(/for \(let p = 1; ; p\+\+\)/.test(ensure),
     '★循环头是无上界的 `for (let p = 1; ; p++)`（p < 2 这类退化循环只取第 1 页）')
  yes(!/\bp\s*[<>]=?\s*\d/.test(ensure),
     '★循环变量 p 不得与任何数字比较（只能用 total 判断）')
  const openDialog = fnBody('openDialog')
  yes(openDialog !== '', '（前提）能定位 openDialog 函数体')
  const ensureAt = openDialog.indexOf('ensurePlaintext(row)')
  const formAt = openDialog.indexOf('form.value = {')
  // ⚠️ 顺序即语义：先拿明文再填表。反了就等于把掩码串当真值写回后端。
  yes(ensureAt > -1 && formAt > -1 && ensureAt < formAt,
     '★编辑时先 ensurePlaintext 再填表单（否则把掩码当真值存回去）')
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
  yes(/listVariables\(props\.projectId, \{ pageSize: MAX_PAGE_SIZE \}\)/.test(drawer),
     '★抽屉按 page_size 上界取（它不分页，要的是本项目全部变量）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
