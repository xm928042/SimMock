/**
 * 全局变量页列表化改版的源码形状断言（2026-10-10，规格
 * `docs/superpowers/specs/2026-10-10-project-vars-list-design.md` §2 / §4 / §5.2）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/project-vars.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ============================== 断言清单（6 组）==============================
 *   0) 前提：三段源码定位得到，读到的是本轮那一版
 *   1) 页头（§2 §4.2）：「刷新」按钮消失、`page-header/title/subtitle` 全局类、
 *      标题与副标题**上下堆叠**、`.vars-actions` 保留、旧四类删干净
 *   2) 筛选行（§4.1）：`el-form :inline class="page-filters"` + 变量名框 +
 *      「查询」「重置」两按钮 + Enter 快捷键 + 「改了字不自动查」+ 全局栅格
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
 *   `asset-library.test.mts` 9f / 9e。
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
 *     去找」这个形状，读不出它翻几页、翻到没有。
 *
 * ★ 规格与代码不符一处（本文件的断言按**代码事实**写，不迁就规格原文）：
 *   规格 §3.2 写「`list_variables` 只有 `ProjectVarsView.vue` 一个前端消费者」，
 *   实际还有 `DataBankDrawer.vue`（变量 Tab）。响应换信封后它同样要改读
 *   `.data.items`，否则抽屉变量表整个空掉且**不报错**。所以第 5 组把它钉住。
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
const filtersBlock = blockAround(tpl, /<el-form\b[^>]*class="page-filters"[^>]*>/, '</el-form>')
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

  // ── 1.3 `.vars-actions` 保留，新建变量仍在页头右侧 ───────────────────────
  const actions = blockAround(headerBlock, /<div class="vars-actions">/, '</div>')
  yes(actions !== '', '（前提）能定位到 .vars-actions 按钮组')
  yes(/<span>新建变量<\/span>/.test(actions), '「新建变量」仍在页头右侧')
  yes(/v-if="canEdit"/.test(actions), '★新建变量仍受 canEdit 门禁（只读用户看不到）')
  yes(/size="small"/.test(actions) && /type="primary"/.test(actions),
     '新建变量仍是 small + primary（§4.2 按钮规格不变）')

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
  yes(/class="page-filters"/.test(filtersBlock), '★筛选行用全局 class="page-filters"（不在本页自定义栅格）')

  // ── 2.1 变量名框 ─────────────────────────────────────────────────────────
  yes(searchInput !== '', '（前提）能定位到绑 keyword 的那个 el-input')
  yes(/placeholder="搜索变量名"/.test(searchInput), '变量名框 placeholder 是「搜索变量名」')
  yes(/clearable/.test(searchInput), '变量名框可清空')
  yes(/class="page-filter-input"/.test(searchInput), '变量名框用全局 class="page-filter-input"')
  // ★ Enter 快捷键：§4.1 的触发规则表里明确保留
  yes(/@keyup\.enter="onQuery\(\)"/.test(searchInput), '★Enter 仍触发查询（快捷键不许被改版顺手删掉）')
  // 「只有一个筛选项，不用 label」——写 label 会让栅格多占一列且与 placeholder 重复
  yes(!/label=/.test(filtersBlock), '（对照）筛选行不用 label（placeholder 已说明）')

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
     '★筛选行走全局栅格（auto-fit minmax(min(200px,100%),1fr)，本页不自造栅格）')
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