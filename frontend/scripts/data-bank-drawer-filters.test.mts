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
import { bodyOf, countOf } from './guard-source.mts'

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
// ★ 2026-11-12 用户反馈：从接口页打开抽屉时，接口变量 Tab 默认应查**当前接口**。
// 挂载点早就传了 `:api-id`，但筛选初值一直是空串 → 切到本 Tab 只看到「先选接口」。
// 反向变异：把初值改回 `('')` → 本条红（运行时另有 verify-databank-iface-default.mjs）。
yes(/const ifaceApiFilter = ref<number \| '' \| undefined>\(props\.apiId \?\? ''\)/.test(code),
  '★接口变量筛选默认预置当前接口（props.apiId，不是空条件）')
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

// ---- 10) 值放大弹窗（★ 2026-10-13 起：超长值点单元格即开，不再靠 tooltip）----
yes(/function openExpandValue\(/.test(code), '★openExpandValue 存在')
yes(/expandValueVisible/.test(code), '★弹窗显隐状态存在')
// 2026-11-12：三处操作列的「放大查看」按钮全部移除 —— 值/目标单元格本身
// 可点开同一个弹窗，操作列那枚是重复入口（用户截图指出按钮多余）。
yes(!/<full-screen \/>/.test(code), '★操作列不再有 FullScreen 放大按钮')
yes(!/dataBank\.expand\b/.test(code), '★无残留的「放大查看」tooltip 引用（按钮删干净）')
// ★ 调用计数钉死重复入口（审计 P2：kebab 断言会被 <FullScreen /> PascalCase
//   等价写法绕过，变异实测漏报）：'target' 只许操作表目标格 1 处，多一处=
//   有人往操作列加回了放大按钮。
yes((code.match(/openExpandCell\(row, 'target'/g) ?? []).length === 1,
  '★openExpandCell target 入口恰 1 处（目标格），多一处=加回了放大按钮')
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
// ★ 2026-10-12 二轮反转：**不再按值长度决定要不要放大**（用户明确要求
//   "内容较短的也要加这个放大"）。上一轮只对 >60 字符的值渲染，短值行只剩两枚
//   按钮，用户要看全/复制一个短值时按钮时有时无，反而要猜"多长才有"。
//   2026-11-12 按钮已删，但「长度门槛」这层判据仍要防它借尸还魂。
yes(!/isLongValue/.test(code), '★放大入口不再按值长度条件渲染（短内容也可点）')
yes(!/VALUE_EXPAND_MIN/.test(code), '★长度阈值常量已删（没有门槛了）')
// 2026-10-13 三轮：调用点从 1 处（操作列那枚按钮）变成 3 处 —— 值列本身也可点，
// 且变量 Tab 有全局/接口变量两张表，两张表的值列都挂了。
// 2026-11-12：操作列按钮移除后回到 2 处（两张表的值列）；再少说明点值打开被删。
yes((code.match(/openExpandValue\(row\)/g) ?? []).length === 2,
   '★openExpandValue 有两处调用（全局变量表 + 接口变量表的值列）')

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

// ---- 11c) 备注列：点文字放大 + 空备注 —（2026-11-12 用户要求）----
// 备注最长 500 字，tooltip 看不全也复制不了；两张变量表与操作表统一成
// 「点备注文字打开 CodeExpandDialog」。
yes((code.match(/openExpandCell\(row, 'description'/g) ?? []).length === 3,
  '★备注放大有三处入口（操作表 + 全局变量表 + 接口变量表）')
yes(!/prop="description" :label="t\('dataBank\.colNotes'\)"[^>]*show-overflow-tooltip/.test(code),
  '★变量表的备注列不再用 show-overflow-tooltip（改点击放大）')
yes(/v-if="row\.description" class="db-cell-link"[\s\S]{0,200}openExpandCell\(row, 'description'/.test(code),
  '★备注单元格可点击放大')
yes(/v-else class="db-empty">—/.test(code), '（前提）空备注显示 —（列位稳定）')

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
  yes(/if \(seq === bankOpsSeq\) \{\s*bankOps\.value = all\s*bankOpsLoadedFor\.value = props\.projectId\s*\}/.test(ee),
    '★赋值前比对代革号，且 bankOpsLoadedFor 在同一 guard 内赋值')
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

// ---- 14) Task 10：AI 写操作完成后的刷新 / 高亮 / 定位接线 ----
// 纯函数语义由 assistant-applied.test.mts 真跑；这里钉「抽屉真的接上了」：
// 订阅/取消、visible 门、批量合并、高亮 3s、row-class-name、非 scoped 样式、
// getOperation 兜底与 WorkbenchView 的提前 return。
console.log('\n-- Task 10：AI 写操作完成后的数据银行接线 --')
yes(/import \{[\s\S]{0,200}onAssistantApplied, shouldAutoOpenBankOp, shouldReloadBankOps[\s\S]{0,120}from '@\/utils\/assistantApplied'/.test(code),
  '★引入 onAssistantApplied / shouldReloadBankOps / shouldAutoOpenBankOp')
yes(/import \{[\s\S]{0,200}lastResourceIdInPage[\s\S]{0,200}from '@\/utils\/assistantApplied'/.test(code),
  '★引入 lastResourceIdInPage（P2-1 命中集合纯函数）')
yes(/onMounted\(\(\) => \{[\s\S]{0,200}stopAssistantApplied = onAssistantApplied\(handleAssistantApplied\)/.test(code),
  '★onMounted 订阅 mp-assistant-applied')
yes(/onUnmounted\(\(\) => \{[\s\S]{0,200}stopAssistantApplied\?\.\(\)/.test(code),
  '★onUnmounted 取消订阅')
yes(/onUnmounted\(\(\) => \{[\s\S]{0,260}resetAppliedState\(\)/.test(code),
  '★卸载时清高亮/timer/队列')

const appliedHandler = bodyOf(code, 'function handleAssistantApplied(')
yes(appliedHandler.length > 0, '（前提）handleAssistantApplied 函数体取到')
yes(/if \(!shouldReloadBankOps\(detail, props\.projectId\)\) return/.test(appliedHandler),
  '★事件先过 shouldReloadBankOps（项目 + bank_op + 非 prefill）')
yes(/if \(!props\.visible\) return/.test(appliedHandler),
  '★隐藏实例零处理（visible 门）')
yes(/appliedQueue\.push\(detail\)/.test(appliedHandler), '★事件入队（同轮合并）')
yes(/queueMicrotask\(\(\) => \{ void flushAppliedBatch\(\) \}\)/.test(appliedHandler),
  '★queueMicrotask 合并成一批')
yes(countOf(appliedHandler, 'void flushAppliedBatch()') === 1,
  '★每轮只排一次 flush（不会 N 条 N 次 reload）')

const flushBody = bodyOf(code, 'async function flushAppliedBatch(')
yes(flushBody.length > 0, '（前提）flushAppliedBatch 函数体取到')
yes(countOf(flushBody, 'await reload()') === 1, '★每批只 await reload() 一次')
yes(/activeTab\.value = 'operations'/.test(flushBody), '★刷新前切到 operations Tab')
// P2-1：不再只看最后一条事件 id，而是先求「当前页命中集合」再取最后一条。
// 这里只钉接线与顺序，语义由 assistant-applied.test.mts 真跑纯函数。
yes(/const hitId = lastResourceIdInPage\(/.test(flushBody),
  '★先用 lastResourceIdInPage 求当前页命中再取最后一条')
yes(/operations\.value\.map\(\(op\) => op\.id\)/.test(flushBody),
  '★传入当前页 id 集合')
yes(/highlightOpId\.value = hitId/.test(flushBody), '★命中 → 写 highlightOpId')
yes(!/ids\[ids\.length - 1\]/.test(code),
  '★不再用 ids[ids.length-1] 判定命中（旧实现会漏高亮，P2-1）')
yes(flushBody.indexOf('lastResourceIdInPage(') < flushBody.indexOf('if (batch.length !== 1) return'),
  '★高亮分支在批量兜底打开之前（有命中就不该走 getOperation）')
yes(/setTimeout\(\(\) => \{[\s\S]{0,120}\}, 3000\)/.test(flushBody),
  '★高亮 3s 后清空')
yes(/clearTimeout\(highlightTimer\)/.test(flushBody), '★重复命中先清旧 timer')
yes(/dirty: pageBridge\.hasDirtyOverlay\(\)/.test(flushBody),
  '★dirty 门读 pageBridge.hasDirtyOverlay()')
yes(/shouldAutoOpenBankOp\(detail, \{[\s\S]{0,220}batchSize: batch\.length/.test(flushBody),
  '★自动打开走 shouldAutoOpenBankOp（含 batchSize）')
yes(/if \(batch\.length !== 1\) return/.test(flushBody), '★批量不逐条自动打开')
yes(/await openAppliedBankOp\(detail\.resource_id as number, projectId, epoch\)/.test(flushBody),
  '★单条 create 不在当前页 → getOperation 兜底打开')

const openApplied = bodyOf(code, 'async function openAppliedBankOp(')
yes(openApplied.length > 0, '（前提）openAppliedBankOp 函数体取到')
yes(/const \{ data \} = await getOperation\(projectId, id\)/.test(openApplied),
  '★不在当前页用 getOperation 拉完整行')
yes(/openOpDialog\(data\)/.test(openApplied), '★取到后 openOpDialog(row)')
yes(/dataBank\.handoffOpUnavailable/.test(openApplied),
  '★getOperation 失败用既有 handoffOpUnavailable 提示')
yes(countOf(openApplied, 'epoch !== appliedEpoch') === 2,
  '★await 后成功/失败路径都复检 epoch')
yes(countOf(openApplied, 'props.projectId !== projectId') === 2,
  '★await 后复检项目未切')

const resetApplied = bodyOf(code, 'function resetAppliedState(')
yes(resetApplied.length > 0, '（前提）resetAppliedState 函数体取到')
yes(/appliedEpoch \+= 1/.test(resetApplied), '★重置时 epoch++（作废在途批次）')
yes(/appliedQueue = \[\]/.test(resetApplied), '★重置时清空待处理队列')
yes(/clearOpHighlight\(\)/.test(resetApplied), '★重置时清高亮与 timer')
yes(/watch\(\(\) => props\.visible[\s\S]{0,600}resetAppliedState\(\)/.test(code),
  '★关抽屉清状态')
yes(/watch\(\(\) => props\.projectId[\s\S]{0,600}resetAppliedState\(\)/.test(code),
  '★切项目清状态')

// P3-4：手动刷新/查询/翻页也要清旧高亮（notes §3「刷新清高亮」）。
const reloadOpsApplied = bodyOf(code, 'async function reloadOpsOnly(')
yes(reloadOpsApplied.length > 0, '（前提）reloadOpsOnly 函数体取到')
yes(/clearOpHighlight\(\)/.test(reloadOpsApplied), '★reloadOpsOnly 入口清旧高亮（P3-4）')
yes(reloadOpsApplied.indexOf('clearOpHighlight()') < reloadOpsApplied.indexOf('listOperations('),
  '★清高亮在拉列表之前')

yes(/function opRowClassName\(\{ row \}: \{ row: BankOperation \}\): string/.test(code),
  '★row-class-name 纯函数存在')
yes(/row\.id === highlightOpId\.value \? 'db-row-highlight' : ''/.test(code),
  '★命中行返回 db-row-highlight')
yes(/:row-class-name="opRowClassName"/.test(code), '★操作表绑定 row-class-name')
yes(/\.db-drawer \.db-row-highlight td\.el-table__cell[\s\S]*?background-color/.test(unscopedCss),
  '★高亮样式写在非 scoped .db-drawer 块')
const scopedCss = styleAt(scopedIdx)
yes(!/db-row-highlight/.test(scopedCss), '★scoped 块里没有高亮样式（Teleport 下 scoped 失效）')

// WorkbenchView：bank_op 事件由抽屉消费，目录树不得白拉一次。
{
  const wb = readFileSync(new URL('../src/views/WorkbenchView.vue', import.meta.url), 'utf8')
  const wbListener = bodyOf(wb, 'const stopAssistantApplied = onAssistantApplied(')
  yes(wbListener.length > 0, '（前提）工作台订阅回调取到')
  yes(/if \(!shouldReloadWorkbenchTree\(detail\)\) return/.test(wbListener),
    '★WorkbenchView 对 bank_op 事件提前 return')
  yes(wbListener.indexOf('shouldReloadWorkbenchTree') < wbListener.indexOf('treeRef.value?.reload()'),
    '★过滤在重拉目录树之前')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
