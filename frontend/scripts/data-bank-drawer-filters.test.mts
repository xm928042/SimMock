/**
 * 数据银行抽屉 redesign（查询栏 / 变量全局·接口二级 Tab / 服务端筛选）源码形状守卫。
 * 2026-10-12 二轮：两个列表改**服务端分页 + 显式查询**后，上一轮的断言整批反向
 * （防抖删了、MAX_PAGE_SIZE 拉满删了、前端筛选搬服务端了），故重写本文件。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/data-bank-drawer-filters.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ⚠️ 与 project-vars.test.mts 同性质：**源码形状断言，只管字符串不管运行时**。
 *    翻页真的只发一次请求、代际号真挡住旧响应、页码夹逼真挡住 422 —— 这些由
 *    后端 test_bank_operation_pagination.py 与 Playwright harness 验证，本文件只钉
 *    「形状别被改回去」。
 * ⚠️ 否定式断言（判「某东西已消失」）一律扫**剥掉 HTML 注释 + 块注释后**的 code，
 *    否则注释里为解释而写的字面量会被判成违规（project-vars.test.mts 同款先例）。
 */
import { readFileSync } from 'node:fs'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) {
    pass++
    console.log('  ✓ ' + label)
  } else {
    fails++
    console.log('  ✗ ' + label)
  }
}

const drawer = readFileSync(
  new URL('../src/components/workbench/DataBankDrawer.vue', import.meta.url),
  'utf8',
)
/** 文案已迁到 locale 目录：模板断言「用了哪个 key、传了什么参数」，目录断言「文案还是那句」 */
const drawerZh = readFileSync(
  new URL('../src/locales/zh-CN/dataBank.ts', import.meta.url),
  'utf8',
)
// 剥 HTML 注释 + 块注释，供否定式断言用。
// ⚠️ 行注释也要剥（只剥行首的 `^[ \t]*//`，不动字符串里的 https://）：
//    本轮删掉的 watch 防抖在**注释里**留了一句「原来这里是 watch([...])」解释
//    为什么删，不剥的话否定式断言会判它违规 —— 与 project-vars.test.mts
//    「注释里为解释而写的字面量会被判成违规」是同一条先例。
const code = drawer
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/^[ \t]*\/\/.*$/gm, '')

// ---- 1) 服务端筛选（★ 承重）：两个列表的筛选都进后端参数，不是前端筛分页数据 ----
yes(/keyword: opKeyword/.test(code), '★操作筛选走后端 keyword（服务端，非前端筛）')
yes(/opType: opTypeFilter/.test(code), '★操作筛选走后端 op_type')
// ⚠️ 必须**计数**：源码里 `page: target,` 有两处（首拉 + 空页重拉）。不断言条数时，
//    删掉其中任意一处，另一处仍让 /page: target,/ 命中 → 翻页主路径不发分页参数这件事
//    会静默逃逸（2026-10-12 变异测试实测：删掉首拉那处，97 条全绿）。
yes((code.match(/page: target,/g) ?? []).length === 2,
  `★两处请求都带 page（首拉 + 空页重拉），实际 ${(code.match(/page: target,/g) ?? []).length} 处`)
yes(/pageSize: opPageSize\.value/.test(code), '★操作列表带 page_size')
yes(/keyword: varKeyword/.test(code), '★全局变量筛选走后端 keyword')
yes(/source: varSourceFilter/.test(code), '★全局变量筛选走后端 source')
yes(/page: varPage\.value/.test(code), '★变量列表带 page（服务端分页）')
yes(!/pageSize: MAX_PAGE_SIZE/.test(code), '★不再按 page_size 上界一把拉满（那是"没有分页"的旧形态）')
yes(!/filteredOperations/.test(code), '★filteredOperations computed 已删除（前端筛分页数据 = 只在第 1 页里搜）')
yes(!/filteredVariables/.test(code), '★filteredVariables computed 不存在（同左）')

// ---- 2) 显式查询（★ 本轮新增）：改输入框不发请求，点「查询」/回车才发 ----
yes((code.match(/@click="onQueryOps"/g) ?? []).length === 1, '★操作有且仅有一个「查询」按钮')
yes((code.match(/@click="onQueryVars"/g) ?? []).length === 1, '★变量有且仅有一个「查询」按钮')
yes(/@keyup\.enter="onQueryOps"/.test(code), '★操作输入框回车 = 查询')
yes(/@keyup\.enter="onQueryVars"/.test(code), '★变量输入框回车 = 查询')
yes(!/watch\(\[varKeyword, varSourceFilter\]/.test(code),
  '★变量不再 watch 筛选条件自动查询（显式查询：改字不查，否则用户搞不清列表对应哪组条件）')
yes(!/watch\(\[opKeyword/.test(code), '★操作同样不 watch 自动查询')
yes(!/varFilterTimer/.test(code), '★防抖 timer 已删除（没有自动查询就没有防抖）')
yes(!/window\.setTimeout/.test(code), '★抽屉里不再有 setTimeout 轮询类残留')

// ---- 3) 分页器（★ 本轮新增）：两个列表各一个，total 驱动 ----
// 2026-10-14 二期 Task 8：接口变量 Tab 也改成服务端分页 → 第三个分页器。
// ⚠️ 计数而不是「至少」：漏掉任意一个，那个列表就退回「只显示第一页、没有翻页入口」。
yes((code.match(/<el-pagination/g) ?? []).length === 3,
  `★恰好三个分页器（操作 + 全局变量 + 接口变量），实际 ${(code.match(/<el-pagination/g) ?? []).length} 个`)
yes(/:total="opTotal"/.test(code), '★操作分页器绑 opTotal（筛选后总数）')
yes(/:total="varTotal"/.test(code), '★变量分页器绑 varTotal')
yes((code.match(/:page-sizes="\[20, 50, 100, 200\]"/g) ?? []).length === 3,
  '★三个分页器档位都是 [20,50,100,200]（与五页及后端 page_size 上界一致）')
yes(/@current-change="onOpPageChange"/.test(code), '★操作翻页有处理器')
yes(/@size-change="onOpSizeChange"/.test(code), '★操作切页长有处理器')
yes(/@current-change="onVarPageChange"/.test(code), '★变量翻页有处理器')
yes(/@size-change="onVarSizeChange"/.test(code), '★变量切页长有处理器')
yes(/:total="ifaceTotal"/.test(code), '★接口变量分页器绑 ifaceTotal（筛选后总数，不是 items.length）')
yes(/@current-change="onIfacePageChange"/.test(code), '★接口变量翻页有处理器')
yes(/@size-change="onIfaceSizeChange"/.test(code), '★接口变量切页长有处理器')
// total 必须来自服务端 count，不能用 items.length（当页条数翻页时会变小）
yes(!/:total="operations\.length"/.test(code), '★操作分页器不用 items.length 当 total')
yes(!/:total="variables\.length"/.test(code), '★变量分页器不用 items.length 当 total')

// ---- 4) 页码边界（★ 承重）：删掉当前页最后一条会制造空页/越界页 ----
// 2026-10-12 二轮：`clampPage` 已删。原因是 EP 的 el-pagination 自带一道「页数变少就
// 回退并 emit current-change」的自纠，而在同一个同步块里先夹页码会让那道 watcher
// 看到已夹过的值、`>` 不成立 → 不再 emit → **不重拉**，表格整个空着而用户以为数据
// 丢了。改成 ProjectVarsView 同款的「拿到空页就退一页再拉一次」。
yes(!/clampPage/.test(code), '★clampPage 已删（它会抵消 EP 的翻页自纠，导致空表格不恢复）')
yes(/r\.data\.items\.length === 0 && target > 1/.test(code),
  '★操作列表拿到空页就退一页再拉一次（不是只夹页码）')
yes(/Math\.min\(target, Math\.max\(1, Math\.ceil\(r\.data\.total \/ opPageSize\.value\)\)\)/.test(code),
  '★操作页码仍夹在末页内（total=0 时回第 1 页）')
yes(/Math\.min\(varPage\.value, Math\.max\(1, Math\.ceil\(vars\.data\.total \/ varPageSize\.value\)\)\)/.test(code),
  '★变量页码仍夹在末页内')
yes((code.match(/if \(operations\.value\.length <= 1 && opPage\.value > 1\) opPage\.value -= 1/g) ?? []).length === 1,
  '★删操作时删的是当前页最后一条就先退一页')
// 2026-10-14 二期 Task 8：两个子 Tab 各有分页状态，退页要按**被删行的 scope** 分流
// —— 删接口变量去退 varPage、删项目变量去退 ifacePage 都是错的（退的是另一张表的页）。
yes(/if \(row\.scope === 'interface'\) \{[\s\S]{0,120}interfaceVars\.value\.length <= 1 && ifacePage\.value > 1\) ifacePage\.value -= 1/.test(code),
  '★删接口变量：删的是当前页最后一条就先退 ifacePage')
yes(/\} else if \(variables\.value\.length <= 1 && varPage\.value > 1\) \{\s*varPage\.value -= 1/.test(code),
  '★删项目变量：删的是当前页最后一条就先退 varPage（另一支）')
// 查询必须回第 1 页：带着第 3 页的页码换筛选条件，用户看到的是「筛完还是这些东西」
yes(/function onQueryOps\(\) \{\s*opPage\.value = 1/.test(code), '★点查询回第 1 页（操作）')
yes(/function onQueryVars\(\) \{\s*varPage\.value = 1/.test(code), '★点查询回第 1 页（变量）')

// ---- 5) 保存/写入后清筛选（沿用上一轮 P1-2）：否则带着旧条件把刚保存的变量筛掉 ----
yes((code.match(/varKeyword\.value = ''/g) ?? []).length >= 2,
  '★onSaveVar/onVarsWritten 都清 varKeyword（≥2 处）')
yes((code.match(/varSourceFilter\.value = ''/g) ?? []).length >= 2,
  '★onSaveVar/onVarsWritten 都清 varSourceFilter')
// 清筛选后还要回第 1 页：新变量按 id 排在最后，留在第 3 页照样看不到
yes((code.match(/varPage\.value = 1/g) ?? []).length >= 3,
  '★查询/保存/写入三处都回第 1 页（≥3 处）')

// ---- 6) 表格绑定与计数 ----
yes(/:data="operations"/.test(code), '★操作表绑 :data="operations"（服务端当前页）')
yes(/:data="variables"/.test(code), '★变量表绑 :data="variables"（服务端当前页）')
// 文案已迁到目录：tabOps 的 zh 是「操作（{n}）」（全角括号），模板只传参数
yes(/t\('dataBank\.tabOps',\s*\{\s*n: opTotal\s*\}\)/.test(code)
  && /tabOps: '操作（\{n\}）'/.test(drawerZh), '★操作 Tab 计数用 opTotal（筛选后总数）')
yes(!/varTotal > variables\.length/.test(code),
  '★「显示前 N 条」截断提示已删除（有分页器后翻页即可，不再需要它兜底）')

// ---- 7) 代际号 + ?? [] 兜底（沿用上一轮，防竞态与脏数据炸 v-for/table）----
yes(/let opSeq = 0/.test(code), '★opSeq 声明')
yes(/const seq = \+\+opSeq/.test(code), '★opSeq 每次取号')
yes(/if \(seq === opSeq\)/.test(code), '★opSeq 赋值前比对（丢旧响应）')
yes(/let varSeq = 0/.test(code), '★varSeq 声明')
yes(/const seq = \+\+varSeq/.test(code), '★varSeq 每次取号')
yes(/if \(seq === varSeq\)/.test(code), '★varSeq 赋值前比对')
yes((code.match(/\?\? \[\]/g) ?? []).length >= 2,
  '★至少两处 ?? [] 兜底（interfaceVars + varSourceOptions）')

// ---- 8) 接口变量：**服务端分页 + 显式查询**（2026-10-14 二期 Task 8 落地）----
// 本轮的反向：上一轮钉的是「stub + 前端筛」（底层未就绪时的临时口径）。底层就绪后
// 这段整体反向 —— 接口 Tab 与全局变量同款：筛选进后端 where、显式查询、服务端分页。
// 承重断言是下面第一与第四条：只要有人把筛选搬回前端（filteredInterfaceVars）或
// 让请求不带 api_id/scope，服务端分页下用户就会「搜一个确实存在的变量却看到空列表」。
yes(!/filteredInterfaceVars/.test(code),
  '★接口变量不再前端筛（服务端分页下前端筛 = 只在当前页里搜）')
yes(/:data="interfaceVars"/.test(code), '★接口表绑 :data="interfaceVars"（服务端当前页）')
// ⚠️ 必须断**请求参数对象里的相邻两行**：`scope: 'interface'` 这个字面量在
//    源码里有两处（新建弹窗的预置 + 这里的请求参数），只断「含」的话把请求里那处
//    改成 global、靠弹窗那处照样绿（2026-10-14 实测：这一条当时没红）。
yes(/scope: 'interface',\s*\n\s*apiId,/.test(code),
  '★接口列表请求带 scope=interface + apiId 相邻两行（不传 api_id 后端直接 400）')
yes(/keyword: ifaceKeyword\.value\.trim\(\) \|\| undefined/.test(code),
  '★接口关键词进后端 keyword（服务端筛选）')
yes(/page: ifacePage\.value/.test(code), '★接口列表带 page（服务端分页）')
yes(/pageSize: ifacePageSize\.value/.test(code), '★接口列表带 page_size')
yes(/const ifaceKeyword = ref\(''\)/.test(code), '★接口变量查询栏仍在')
yes((code.match(/@click="onQueryIfaceVars"/g) ?? []).length === 1,
  '★接口变量有且仅有一个「查询」按钮（显式查询，不 watch 自动查）')
yes(/@keyup\.enter="onQueryIfaceVars"/.test(code), '★接口输入框回车 = 查询')
yes(!/watch\(\[ifaceKeyword/.test(code), '★接口筛选不 watch 自动查询（改字不发请求）')
// 接口下拉的**必选**：未选接口不发请求（发了必 400），列表清空并给出提示。
// ⚠️ 判据必须是**假值**而不是 `=== ''`：el-select 的 clearable 清空时 emit 的是
//    undefined（EP DEFAULT_VALUE_ON_CLEAR），只按空串判的话「清空接口」会走进
//    「带 scope=interface 但不带 api_id」的请求 → 后端 400（2026-10-14 实测 EP 源码）。
yes(/if \(!apiId\)/.test(code),
  '★未选接口时不发请求（后端 scope=interface 不带 api_id 是 400）')
yes(/apiOptions/.test(code) && /listApis\(props\.projectId, 200\)/.test(code),
  '★接口下拉数据源是项目接口列表，且拉全量（默认 20/页会截断）')
yes(/api_name/.test(code), '★接口列显示 api_name（后端 join 带出）')
yes(/const ifaceKeyword = ref\(''\)/.test(code), '★接口变量查询栏仍在（对接后自动生效）')

// ---- 9) 按钮位置（照 ProjectVarsView 裁决）：新建属于列表数据的动作，与查询同排 ----
yes(/db-filter-acts/.test(code), '★查询栏有动作区（查询 + 新建同排）')
yes((code.match(/db-filter-acts/g) ?? []).length >= 3,
  '★动作区在两处查询栏各出现 + 一处样式（≥3 次）')
// 新建按钮从各自 toolbar 搬走了，toolbar 只剩说明文案
yes(!/<el-button v-if="!readonly" size="small" type="primary" @click="openOpDialog\(\)">/.test(code),
  '★「新建操作」已从 toolbar 搬去查询栏')
yes(!/<el-button v-if="!readonly" size="small" type="primary" @click="openVarDialog\(\)">/.test(code),
  '★「新建变量」已从 toolbar 搬去查询栏')

// ---- 10) 值放大弹窗（★ 本轮新增：超长值只有 tooltip 看不全也复制不了）----
yes(/function openExpandValue\(/.test(code), '★openExpandValue 存在')
yes(/expandValueVisible/.test(code), '★弹窗显隐状态存在')
yes(/<full-screen \/>/.test(code), '★用 FullScreen 图标（与 ProjectVarsView 的放大查看同款）')
yes(/expandValueText/.test(code), '★弹窗内容取自 row.value（本抽屉列表就是明文，不另拉接口）')
// 2026-10-12 二轮：弹窗本体挪到共享组件 CodeExpandDialog（三处放大窗口共用一份），
//   所以这里不再断「本文件里有 textarea + readonly」，改断**接上了共享组件且是只读**。
//   长得像能改却改不动比没有更坏 —— readonly 这个 prop 就是那道闸。
yes(/<code-expand-dialog/.test(code), '★值放大弹窗复用共享 CodeExpandDialog（三处一份实现）')
yes(/v-model:text="expandValueText"/.test(code), '★弹窗文本走 v-model:text')
yes(/storage-key="simmock:db-var-value-wrap"/.test(code), '★换行状态有独立记忆 key（不与别处抢同一个开关）')
// ⚠️ 必须锚在**标签的属性位**：早先写成 /<code-expand-dialog[\s\S]*?readonly/，而
//    `readonly?: boolean`（props 声明）就在该标签之后 → 正则命中它也算过，标签上到底
//    有没有传 prop 根本没验证（变异实测：把 prop 删掉/改成 data-x，97 条全绿）。
//    现在要求 `<code-expand-dialog` 与 `readonly` 之间**不出现 `>`**（即还在开标签内）。
//    判据取 `<code-expand-dialog` 到**它自己的 `/>`** 之间那一段 —— props 声明
//    （`readonly?: boolean`）在组件文件的 script 里，不在这个片段内。
const cexOpen = /<code-expand-dialog[\s\S]*?\/>/.exec(code)?.[0] ?? ''
yes(cexOpen !== '', '（前提）能定位 code-expand-dialog 整个开标签')
yes(/\breadonly\b/.test(cexOpen), '★开标签内传了 readonly（不是被 props 声明冒充）')
yes(/expandValueTitle\.value = t\('dataBank\.expandValueTitle',\s*\{\s*name: row\.name\s*\}\)/.test(code)
  && /expandValueTitle: '变量值：\{name\}'/.test(drawerZh), '★弹窗标题带变量名')
// ★ 2026-10-12 二轮反转：**不再按值长度决定要不要这枚按钮**（用户明确要求
//   "内容较短的也要加这个放大"）。上一轮只对 >60 字符的值渲染，短值行只剩两枚
//   按钮，用户要看全/复制一个短值时按钮时有时无，反而要猜"多长才有"。
//   一致的入口比"只在需要时出现"更重要 —— 按钮一直在，点开可能一行也可能 850 字符。
yes(!/isLongValue/.test(code), '★放大按钮不再按值长度条件渲染（短内容也有）')
yes(!/VALUE_EXPAND_MIN/.test(code), '★长度阈值常量已删（没有门槛了）')
// 2026-10-13 三轮：调用点从 1 处（操作列那枚按钮）变成 3 处 —— 值列本身也可点，
// 且变量 Tab 有全局/接口变量两张表，两张表的值列都挂了。退化成 1 说明点值打开被删。
yes((code.match(/openExpandValue\(row\)/g) ?? []).length === 3,
   '★openExpandValue 有三处调用（操作列按钮 + 两张表的值列）')

// ---- 11b) 值列：悬浮层已废弃，改成点值本身开放大（2026-10-13 三轮）----
// 悬浮层（db-value-tip + <pre>）的三个问题：多行值与 850 字符长值仍被 popper 的
// max-width 截断、要看一眼先等 150ms、以及窗口边缘会把浮层裁掉。
// 现在点值即开 CodeExpandDialog（与操作表「目标」列同一个弹窗）。
yes(!/prop="value" label="值" min-width="200" show-overflow-tooltip/.test(code),
  '★值列不用 show-overflow-tooltip（EP 默认 tooltip 把换行压成空格、长值被裁）')
yes(!/db-value-tip/.test(code), '★值列的悬浮层已废弃（db-value-tip 不再出现）')
yes(!/db-tip-pre/.test(code), '★浮层的 <pre> 已随之删除')
yes(/class="db-cell-text db-cell-clickable"[\s\S]{0,120}@click="openExpandValue\(row\)"/.test(code),
  '★点值本身打开放大（db-cell-clickable + openExpandValue）')
yes(/\.db-cell-clickable/.test(code) && /cursor: pointer/.test(code),
  '★可点击的值单元格有 cursor: pointer（affordance）')
// 全局样式必须在**非 scoped 块**里：tooltip 浮层经 Teleport 挂到 body 下，scoped 的
// data-v 到不了那儿（本文件 .db-drawer 那条同理）。
// ⚠️ 必须真的检查"在哪个块里"：早先只断 `db-value-tip ... white-space: pre-wrap` 文本
//    存在，而把整块搬进 scoped 块也仍满足该正则 → 断言名不副实（变异实测：搬进 scoped
//    块后 97 条全绿，而浮层会静默丢样式）。
const styleBlocks = drawer.match(/<style[^>]*>/g) ?? []
const scopedIdx = styleBlocks.findIndex((t) => /scoped/.test(t))
const unscopedIdx = styleBlocks.findIndex((t) => !/scoped/.test(t))
yes(unscopedIdx >= 0, '★存在一个非 scoped 的 <style> 块（Teleport 出去的浮层靠它）')
// 按块边界切：第 i 个 <style> 到第 i+1 个 <style>（或文件尾）之间。
// ⚠️ 不能简单 slice(from)——那会把后面所有块都包进去，于是"scoped 块里没有 X"
//    这条会因为下一个非 scoped 块含 X 而永远为假。
const styleAt = (idx: number) => {
  if (idx < 0) return ''
  const from = drawer.indexOf(styleBlocks[idx])
  const nextOpen = drawer.indexOf('<style', from + 1)
  return nextOpen < 0 ? drawer.slice(from) : drawer.slice(from, nextOpen)
}
const unscopedCss = styleAt(unscopedIdx)
// 2026-10-13：值列悬浮层（db-value-tip / db-tip-pre）已废弃，改成点值开
// CodeExpandDialog，那两条"pre-wrap 在非 scoped 块里""浮层能 break-all"的
// 守卫随之失去对象（放大窗口的换行/断行由 CodeExpandDialog 自己负责）。
// 单元格自身仍要单行截断 —— 这条与浮层无关，留着。
yes(/db-cell-text[\s\S]*?text-overflow: ellipsis/.test(drawer),
  '★单元格自身仍单行截断（不放纵表格行高）')

// ---- 11) 一屏布局（★ 本轮新增：列表固定一屏、页码沉底、超出滚动）----
yes(/class="db-drawer"/.test(code), '★el-drawer 带 db-drawer 限定类')
// ★承重：drawer 经 Teleport 挂到 body 下，scoped 的 :deep() 到不了那儿
//   （编译成 [data-v-x] .el-drawer__body，匹配不上），必须有一个**非 scoped** 样式块
const drawerStyle = drawer.slice(drawer.lastIndexOf('<style>'))
yes(/<style>/.test(drawer.slice(drawer.indexOf('<style', drawer.indexOf('</style>')))) ,
  '★存在非 scoped 样式块（第二个 <style>，无 scoped 属性）')
yes(/db-drawer \.el-drawer__body[\s\S]*?display: flex/.test(drawerStyle),
  '★.el-drawer__body 是 flex column（一屏布局的根）')
yes(/db-drawer \.el-tab-pane[\s\S]*?min-height: 0/.test(drawerStyle),
  '★.el-tab-pane 有 min-height:0（flex 子项默认 auto，不归 0 就压不动）')
yes(/db-drawer \.db-table-scroll[\s\S]*?overflow: auto/.test(drawerStyle),
  '★表格滚动区 overflow:auto（超出部分内部滚，不把抽屉顶高）')
yes((code.match(/db-table-scroll/g) ?? []).length >= 3,
  '★三张表都包了滚动区（操作/全局变量/接口变量，≥3 次）')
// 区分类名：EP 默认渲染全部 tab-pane，不带类名的定位会同时命中两张表
yes(/db-ops-table/.test(code), '★操作表有区分类 db-ops-table')
yes(/db-vars-table/.test(code), '★变量表有区分类 db-vars-table')
yes(/db-filter-ops/.test(code), '★操作查询栏有区分类 db-filter-ops')
yes(/db-filter-vars/.test(code), '★变量查询栏有区分类 db-filter-vars')

// ---- 11c) 翻页只拉列表（★ C-2）+ 不自己取代革号（★ 防静默不刷新）----
yes(/async function reloadOpsOnly\(/.test(code), '★有 reloadOpsOnly（翻页专用，只拉操作列表）')
yes(/onOpPageChange[\s\S]{0,80}reloadOpsOnly\(\)/.test(code),
  '★翻页走 reloadOpsOnly，不是全量 reload')
// bank-usage 要扫全项目模板 + 逐条正则扫 response_body，翻页不该背它
yes(!/onOpPageChange[\s\S]{0,120}reload\(\)/.test(code),
  '★翻页不再触发全量 reload（因而不会打 bank-usage）')
// ★ 承重：reloadOpsOnly **不能自己 ++opSeq**，否则会把 reload 持有的 seq 顶过期，
//   后面 listVariableSources 与 bank-usage 的 `seq === opSeq` 永远不成立 → 那两处
//   静默不刷新，且没有任何报错。这个 bug 是修 C-2 时引入又自查出来的。
const opsOnlyBody = /async function reloadOpsOnly[\s\S]*?\n}/.exec(code)?.[0] ?? ''
yes(opsOnlyBody !== '', '（前提）能定位 reloadOpsOnly 函数体')
yes(!/\+\+opSeq/.test(opsOnlyBody),
  '★reloadOpsOnly 不自己取代革号（否则来源下拉/引用看板静默不刷新）')
yes(!/if \(seq === opSeq\)/.test(opsOnlyBody),
  '★reloadOpsOnly 里没有 seq 比对（代革号由最外层入口管）')

// ---- 12) ExampleEditor 侧：信封适配 + 全量翻页的代革号 ----
{
  // ExampleEditor 也要读 .items（它调的是同一个 listOperations）
  const ee = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
  yes(/all\.push\(\.\.\.data\.items\)/.test(ee),
    '★ExampleEditor 读 data.items（信封适配，不是把 data 当数组）')
  yes(/pageSize: MAX_PAGE_SIZE/.test(ee),
    '★ExampleEditor 按 page_size 上界翻页（要的是全量：步骤下拉 + 变量来源映射）')
  yes(/p \* MAX_PAGE_SIZE >= data\.total/.test(ee),
    '★翻完就停（不是死循环；total=0 时第一轮即 break）')
  // ★ 代革号：loadBankOps 有 5 个调用方，连点两下就并发。没有它，先发后至会把
  //   bankOps 覆盖成旧全集 → "刚建的操作在下拉里找不到"，用户以为没保存成功。
  yes(/let bankOpsSeq = 0/.test(ee), '★loadBankOps 有代革号 bankOpsSeq')
  yes(/const seq = \+\+bankOpsSeq/.test(ee), '★每次调用取号')
  yes(/if \(seq !== bankOpsSeq\) return/.test(ee),
    '★翻页途中发现有更新的加载在飞就丢弃（不覆盖）')
  yes(/if \(seq === bankOpsSeq\) bankOps\.value = all/.test(ee),
    '★赋值前比对代革号')
}

// ---- 13) CodeExpandDialog：换行双 CSS 属性 + text 档不出格式化按钮 ----
{
  // 2026-10-12 变异测试：删 `:style="wrapStyle"`、把 pre-wrap/break-word 改成 pre/normal、
  // 把 v-if="showFormat" 改恒真 —— 6 个守卫文件**全部全绿**（这三点在 scripts/ 下零引用）。
  // 真机侧只有 verify-databank-pagination.mjs 覆盖，而它要起双服务、不在 npm test 里。
  // 所以这里补形状断言，让 `npm test` 也能兜住。
  const cex = readFileSync(
    new URL('../src/components/common/CodeExpandDialog.vue', import.meta.url), 'utf8')
  const cexTpl = cex.slice(0, cex.indexOf('</template>'))

  yes(/:style="wrapStyle"/.test(cexTpl),
    '★textarea 绑了 :style="wrapStyle"（换行开关真的接到 CSS 上）')
  // ★ 两个属性都得有，少一个都不折（都是实测踩出来的坑）
  yes(/whiteSpace: wrapOn\.value \? 'pre-wrap' : 'pre'/.test(cex),
    '★wrapStyle 切 white-space（pre-wrap/pre）—— 否则被 .op-code-input 的 pre 覆盖')
  yes(/overflowWrap: wrapOn\.value \? 'break-word' : 'normal'/.test(cex),
    '★wrapStyle 切 overflow-wrap（break-word）—— 否则无空格超长单词折不动')
  // text 档不该出格式化按钮（点了只做 trim，看起来像坏了）
  yes(/const showFormat = computed\(\(\) => props\.canFormat && props\.format !== 'text'/.test(cex),
    '★showFormat 排除 text 档（URL/备注不渲染格式化按钮）')
  yes(/v-if="showFormat"/.test(cexTpl), '★格式化按钮的 v-if 用的是 showFormat（不是恒真）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
