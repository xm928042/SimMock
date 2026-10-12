/**
 * 资源库页本轮改动的源码形状断言（2026-10-09）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/asset-library-edit.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ============================== 断言清单（6 组 / 200 条）==============================
 *   1) 需求①「MIME → 文件格式」：列改名 + url 型走 `—` 分支 + 其余列没被改坏
 *   2) 需求③「URL 悬浮看全地址」：原生 title 换成 el-tooltip，链接功能仍在
 *   3) 需求②「重命名 → 编辑弹窗」：dialog/form、两条正则逐字共用一份、引用数警告、
 *      url 只在 url 型下发、失败有兜底、操作列仍是三个控件 + 只读 gate 不变
 *   4) 需求④「两个互斥按钮 → 两态滑块」
 *   5) 回归：`AssetRefCell` 的引用串必须响应式（2026-10-09 修的 stale-const 缺陷）
 *   6) 2026-10-10 改版：页头走全局 page-* 三件套且上下堆叠 / 删「刷新」/
 *      筛选改 `el-form :inline` + 「查询」「重置」（触发规则逐条）/ ID 校验挪到
 *      点查询时 / 配额行降为次级并把 ×1.33 搬进 tooltip / 删「展示」列 + 操作列 130
 *
 * 本文件做过**变异测试**（临时脚本，跑在 /tmp 的沙盒副本上，绝不改工作区）：
 * 累计 84 个变异全部被捕获（2026-10-09 轮 49 个 + 2026-10-10 轮 35 个）。
 * 已修的恒真/过窄判据在下面各自标了「实测 ESCAPED」：
 * ①`ref_count > 0` 断成子串匹配 → 取反的写法照样含那串字符；
 * ②`Delivery` 类型断「含 inline | attachment」→ 加第三态照样含；
 * ③切换后重取只断「含 reload」→ 挪进 catch（成功路径不重取）照样绿；
 * ④网址校验文案扫「剥掉注释后的代码」→ `http://` 被当注释起点、文案后半句被吃掉；
 * ⑤（2026-10-10）非法 id 分支只断「`if (!res.ok)` 在 reload 之前」→ 把 return
 *   去掉（非法 id 也照样发请求、后端回 422）照样绿，已改成断**分支体里有 return**；
 * ⑥（2026-10-10）操作列宽度断 `width="1[0-4][0-9]"`（规格 §4 原文）→ `width="100"`
 *   也满足，而 100 装不下 编辑+滑块+删除，已改成钉确切值 130。
 *
 * ⚠️ 安全：这条断言（`raw-content` 必须不设）值得单独记住 —— el-tooltip 的
 *   content 在 `raw-content` 打开时是 `innerHTML`。这里的 content 是**用户自己
 *   填的地址**，而 `^https?:\/\/\S+$` 拦不住 `http://a"><svg/onload=...>`
 *   这种无空白串，所以「为了好看」顺手加 raw-content 就是存储型 XSS。
 *   浏览器里用该 payload 实测过：脚本未触发、按纯文本逐字显示。
 * ===========================================================================
 *
 * ⚠️⚠️ **本组是源码形状断言，只管字符串不管运行时** —— 与
 * `asset-library.test.mts` 第 11 组同一性质，先例在那里。它成立的原因是
 * 仓库没有 vitest / jsdom、也没有 SFC 编译链，`.vue` 在 node 运行器里
 * import 不了（`<script setup>` 挂不上组件树）。
 *
 * **它守不住什么**（写明是为了让下一个人不要把它当成行为验证）：
 *   - 把绑定换成恒真的表达式（`:content="''"`、`:rules="{}"`）它照样绿；
 *   - 模板里 `<el-tooltip>` 包了 `<a>`，但 `<a>` 少了 `href` —— 只要
 *     `:href` 那行还在就绿（所以下面额外断了一条「href 真在」）；
 *   - 「保存时 url 只在 url 型带上」只能读源码里的 `if`，读不出运行时分支。
 *   真正的运行时兜底是 `npm run vue-tsc`（模板表达式类型检查）与浏览器实测。
 *
 * **判据一律扫「剥掉注释后的代码/模板」**：本项目已被「把断言翻转的注释写进
 * 源码」骗过四次（见 asset-library.test.mts 9f / 9e）。所以凡是否定式守卫
 * （「原生 title 已消失」「没有 ElMessageBox.prompt」）都扫注释剥离后的版本；
 * 只有「逐字计数」那类需要数全文字面量的才扫全文，且源码里刻意不复述那两个
 * 正则字面量（否则注释自己就成第二份拷贝，计数就废了）。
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

const view = readFileSync(new URL('../src/views/AssetLibraryView.vue', import.meta.url), 'utf8')
const api = readFileSync(new URL('../src/api/assets.ts', import.meta.url), 'utf8')

/** 剥掉注释的代码（`//` 与块注释）。⚠️ 会吃掉字符串里的 `//`，故只用于否定式守卫。 */
const stripCode = (s: string): string =>
  s.replace(/\/\/[^\n]*/g, '').replace(/\/\*[\s\S]*?\*\//g, '')
/** 剥掉 HTML 注释的模板段 —— 注释里写 `:title="row.url"` 能把判据骗过 */
const stripTpl = (s: string): string => s.replace(/<!--[\s\S]*?-->/g, '')

const tplStart = view.indexOf('<template>')
const scriptStart = view.indexOf('<script setup')
const styleStart = view.indexOf('<style scoped>')
yes(tplStart > -1 && scriptStart > tplStart && styleStart > scriptStart,
   '（前提）模板段 / script 段 / style 段都定位得到')

const tpl = stripTpl(view.slice(tplStart, scriptStart))
const scriptRaw = view.slice(scriptStart, styleStart)
const code = stripCode(scriptRaw)
const style = view.slice(styleStart)

/** 取某列的整段源码：从它所属的 `<el-table-column` 开标签到下一列为止（含开标签属性）。 */
const columnOf = (label: string): string => {
  // ⚠️ 必须**从主表的 <el-table> 之后**开始找 `label="X"`：筛选框的 el-form-item
  //   也叫 label（本轮给资源库的三个筛选项加了 `label="资源名"` 等），
  //   全局 indexOf 会先命中筛选框，把「资源 ID」列定位到 el-form-item 上，
  //   于是下面三条列断言全部假红（实测踩到）。
  // ⚠️ 2026-10-10 二次踩坑：页面里现在有**两个** el-table —— 主表 + 「已选资源」
  //   弹窗里的表。而 `indexOf('<el-table ')`（带空格）首次命中的是**弹窗那个**
  //   （它写成单行 `<el-table :data=...`），主表是多行 `<el-table\n` 匹配不到。
  //   于是 searchFrom 被推到弹窗里，位于它之前的主表列全都定位不到。
  //   改成：认 `<el-table` 前缀（不要求空格），且从 `.mp-page` 之后开始找 ——
  //   弹窗按约定放在 .mp-page **外面**，天然被排除。
  //   判据用 `<el-table-column` 前缀而不是裸 label= —— 前者只有表格列会有。
  const tableAt = (() => {
    const pageAt = view.indexOf('class="mp-page"')
    const from = pageAt < 0 ? 0 : pageAt
    const at = view.indexOf('<el-table', from)
    return at < 0 ? view.indexOf('<el-table ') : at
  })()
  const searchFrom = tableAt < 0 ? 0 : tableAt
  const at = view.indexOf(`<el-table-column`, searchFrom)
  let found = -1
  let from = searchFrom
  for (;;) {
    const hit = view.indexOf(`<el-table-column`, from)
    if (hit < 0) break
    const tagEnd = view.indexOf('>', hit)
    if (view.slice(hit, tagEnd).includes(`label="${label}"`)) { found = hit; break }
    from = hit + 1
  }
  if (found < 0) return ''
  const next = view.indexOf('<el-table-column', found + 1)
  const end = next < 0 ? view.indexOf('</el-table>', found) : next
  return view.slice(found, end)
}
/** 取从 `start` 起的函数体（到顶格 `}` 为止）；找不到返回 ''。 */
const fnBody = (name: string): string => {
  const at = code.indexOf(`function ${name}(`)
  if (at < 0) return ''
  const end = code.indexOf('\n}\n', at)
  return end < 0 ? '' : code.slice(at, end)
}

/* ===========================================================================
 * 1) 需求①：MIME 列改名 + url 型显示 `—`（回归钉：其余 9 列一个都没改坏）
 * ========================================================================= */
console.log('\n== 1) 「MIME」列改名为「文件格式」（需求①） ==')
{
  // 缺陷：`application/octet-stream` 是「判不出来时的降级值」而不是真实格式。
  //   列表里照原样显示 = 告诉用户「这是个二进制文件」，而 URL 型压根不存字节、
  //   mime 无从嗅探（后端硬编码，绝不按扩展名推断）—— 纯误导。
  yes(/<el-table-column[^>]*label="文件格式"/.test(tpl), '有「文件格式」列')
  // ⚠️ 必须扫剥掉注释后的模板：本轮在该列上方写了长注释解释「—」的来由，
  //   注释里若出现 label 就把这条判据变成恒真。
  yes(!/label="MIME"/.test(tpl), '列名不再是英文 MIME')

  const fmtCol = columnOf('文件格式')
  yes(fmtCol !== '', '（前提）能定位到「文件格式」列的整段')
  // url 型必须走 `—` 分支，而不是直接渲染 mime
  yes(/row\.kind === 'url'\s*\?\s*'—'\s*:\s*row\.mime/.test(fmtCol),
     '★该列 url 型显示 `—`，非 url 型才显示 mime')
  // ⚠️ 反向守卫：只断「含 `—`」的话，把三元写反（url 型显示 mime）照样绿；
  //   上面那条已经断了两侧，但这里再钉一次「不再有裸的 prop="mime" 渲染」：
  //   若有人退回 `prop="mime" show-overflow-tooltip`（没有插槽、没有分支），
  //   上面的正则会因为该列里根本不含 `row.kind` 而红 —— 双保险。
  yes(!/prop="mime"/.test(fmtCol), '该列不再是 prop="mime" 的裸渲染（分支不会丢）')

  // 宽度 150 → 120：`application/octet-stream` 最长，但 url 型已经不显示了
  yes(/width="120"/.test(fmtCol), '宽度收窄到 120（那一列不再显示最长的 mime）')

  // ── 回归钉：整张表的列顺序与宽度必须逐个不变 ─────────────────────────────
  // 缺陷：改列时顺手动了别的列的 width（最容易发生的是「文件格式」宽度让出来的
  //   余量随手补给「名称」，而名称是 min-width，一改就挤坏窄屏布局）。
  //   这条把十列的 label / width / min-width / 顺序一次性钉住。
  // ⚠️ 只抓**主表**的列：全文件 matchAll 会把「已选资源」弹窗里那张表的 5 列
  //   也算进来（那批的宽度是另一套），九列断言立刻假红。
  //   ⚠️ 不能简单「从 .mp-page 起点截断」：弹窗按约定放在 .mp-page 的 </div>
  //   之后，仍在截断区间内（实测那样仍抓到 16 列）。正确做法是**截到主表的
  //   </el-table> 为止** —— 弹窗里的表在它之后，天然被排除。
  const mainTableSrc = (() => {
    const start = view.indexOf('<el-table')
    if (start < 0) return view
    const end = view.indexOf('</el-table>', start)
    return end < 0 ? view.slice(start) : view.slice(start, end + '</el-table>'.length)
  })()
  const columns = [...mainTableSrc.matchAll(/<el-table-column\b([^>]*)>/g)].map((m) => {
    const attrs = m[1] ?? ''
    const pick = (n: string) => new RegExp(`${n}="([^"]*)"`).exec(attrs)?.[1] ?? ''
    // ⚠️ 必须先取 min-width：`width="([^"]*)"` 也会在 `min-width="160"` 里命中
    const minWidth = pick('min-width')
    return {
      type: pick('type'),
      label: pick('label'),
      width: minWidth ? '' : pick('width'),
      minWidth,
      fixed: pick('fixed'),
    }
  })
  // ⚠️ 2026-10-10 四轮：加了批量删除，表格多出**一列多选**（type="selection"）。
  // ⚠️ 2026-10-10 七轮：又加了**一列行号**（type="index" label="#"），与调用日志/
  //    用户管理一致（用户反馈「缺少序号」）。所以现在是：多选 + 行号 + 原九列。
  //    把这两列功能列单列出来断，原九列的 label / 顺序 / 宽度**逐一不变**
  //    —— 那九条才是这组原本要守的东西（删「展示」列的成果不能被后续改动顺手改掉）。
  const selCols = columns.filter((c) => c.type === 'selection')
  const idxCols = columns.filter((c) => c.type === 'index')
  const bodyCols = columns.filter((c) => c.type !== 'selection' && c.type !== 'index')
  eq(selCols.length, 1, '★恰有一列多选（批量删除用，不能多也不能少）')
  eq(selCols[0]?.width, '44', '多选列宽 44（勾选框 14 + 单元格内距，再窄就点不准）')
  // 行号列：宽 96 与调用日志/用户管理逐字一致，且必须跨页连续（服务端分页）
  eq(idxCols.length, 1, '★恰有一列行号（用户反馈「缺少序号」）')
  eq(idxCols[0]?.label, '#', '行号列 label 是 #')
  eq(idxCols[0]?.width, '96', '★行号列宽 96（与调用日志/用户管理一致；.cell padding 吃 24px，数字放不下会逐字换行）')
  yes(/:index="rowIndex"/.test(tpl),
     '★行号列绑 :index="rowIndex"（服务端分页下跨页连续，否则每页都从 1 重来）')
  yes(/makeRowIndex/.test(code), '★rowIndex 由 makeRowIndex 生成（(page-1)*pageSize + 下标 + 1）')
  // 行号列必须在多选列之后、其余列之前
  const order = columns.map((c) => c.type === 'selection' ? 'sel' : c.type === 'index' ? 'idx' : c.label)
  const selAt = order.indexOf('sel'), idxAt = order.indexOf('idx')
  yes(selAt === 0 && idxAt === 1, '★列序是 多选 → 行号 → 业务列')
  eq(bodyCols.map((c) => c.label),
     ['预览', '名称', '资源 ID', '类型', '文件格式', '大小', '尺寸', '引用', '操作'],
     '★其余九列的 label 与顺序不变（2026-10-10 删掉了「展示」列，其余一列没动）')
  eq(bodyCols.map((c) => c.width || (c.minWidth ? `min ${c.minWidth}` : '')),
     // 「操作」列 130 → 148（2026-10-10 对抗审计 D/E 项）：130 是「.al-ops 没有 gap」
    //   时代的值 —— 编辑/滑块/删除三个控件零间距贴死，在 130px 格里读起来像一坡。
    //   现在 .al-ops 补了 gap:10px，窄度需要 132px 才不挤，故放到 148。
     ['72', 'min 160', '136', '110', '120', '96', '96', '76', '148'],
     '★其余九列的宽度逐一不变（「操作」200 → 148，那八列一个都没动）')
  // 设计反转（2026-10-13 订正）：**没有任何列** fixed。
  //   f7f1ede 有意去掉 projects / vars / assets 三页操作列的 fixed="right"：EP 给
  //   固定列渲染一个独立克隆表、绝对定位到容器右边，与主表列位置错开；在「全部
  //   显示 + 横向滚」下只会添乱（用户明确选了该方案）。原断言「只有操作列固定
  //   右侧」是更早一轮的意图。「没被乱加 fixed」改由断言一列都不能有来承担。
  eq(bodyCols.filter((c) => c.fixed).map((c) => c.label), [],
     '没有任何列被加 fixed（EP 克隆表会与主表列错位）')
  // 「名称」必须还是 min-width：它要吃掉改动让出来的余量
  yes(/label="名称"[^>]*min-width="160"/.test(tpl), '「名称」仍是 min-width=160（继续吃余量）')
}

/* ===========================================================================
 * 2) 需求③：原生 `:title` → el-tooltip（链接功能不许被顺手删掉）
 * ========================================================================= */
console.log('\n== 2) URL 悬浮显示完整地址（需求③） ==')
{
  const at = tpl.indexOf('class="al-external"')
  const anchor = at < 0 ? '' : tpl.slice(Math.max(0, at - 200), at + 400)
  yes(anchor !== '', '（前提）能定位到 url 型那个链接')

  // 缺陷（原生 title 的四条）：①悬停约 1s 才出，扫一眼的节奏里根本等不到；
  //   ②系统样式、深色底上白底黑字且**不可选中**，想复制一段长 URL 复制不了；
  //   ③单行不换行，超过一屏的地址只能看到开头；
  //   ④窄屏/键盘焦点下不触发。
  // ★ 扫**剥掉注释后的模板**：本轮在 `<a>` 上方写了「为什么换掉原生 title」的长注释，
  //   注释里必然出现 `:title="row.url"` 这个字面量，全文匹配会判成「还在」。
  yes(!/:title="row\.url"/.test(tpl), '★原生 :title="row.url" 已消失（不是留在注释里）')
  yes(!/:title=/.test(anchor), '这个 <a> 上没有任何原生 title 属性')

  // 提示内容必须还是完整的 url（换提示不是换信息）
  yes(/<el-tooltip[\s\S]{0,300}?:content="row\.url"/.test(tpl), '用 el-tooltip 显示完整 url')
  yes(/popper-class="al-url-tip"/.test(tpl), 'tooltip 带 popper-class（要限宽与换行样式）')

  // ★ 反面对照：换提示 ≠ 删入口。`<a>` 必须仍在且仍能新标签打开，
  //   否则 URL 型资源就没有出口了 —— 用户无从确认自己填的地址对不对。
  yes(/<a\b/.test(anchor), '★<a> 仍在（没有把链接功能一起删掉）')
  yes(/:href="row\.url"/.test(anchor), '★<a> 仍绑着 href（仍可点开）')
  yes(/target="_blank"/.test(anchor), '★仍在新标签打开')
  yes(/rel="noopener noreferrer"/.test(anchor), '仍带 rel="noopener noreferrer"')
  // 提示层包住链接：el-tooltip 只有一个子元素，链接必须在它里面
  yes(/<el-tooltip[^>]*>\s*<a\b/.test(tpl), 'tooltip 包住 <a>（链接在触发区里）')

  // 等宽 + 换行 + 可选中：长 URL 要能看完、能进去复制
  //
  // ⚠️⚠️ **安全：`raw-content` 必须保持不设**（element-plus 2.14.2，
  //   `tooltip.vue_vue_type_script_setup_true_lang.mjs` 里 content 的渲染是
  //   `rawContent ? createElementBlock('span', { innerHTML: content })`
  //             : createElementBlock('span', toDisplayString(content))`）。
  //   默认关 → 走 `toDisplayString`，是**文本插值**，安全。
  //   一旦有人为了「让 URL 好看点」加上 `raw-content`，这个插值就变成 innerHTML ——
  //   而这里的 content 是**用户自己填的地址**，于是变成存储型 XSS：
  //   `http://a"><svg/onload=...>` 这类无空白串能同时通过后端/前端那条
  //   `^https?:\/\/\S+$`，别人悬停这个 🔗 就执行。原生 `:title` 反而没这个面
  //   （title 永远是纯文本），所以换实现时**不能顺手带上 raw-content**。
  yes(!/raw-content/.test(tpl), '★tooltip 未开 raw-content（开了就是 innerHTML，用户填的 URL 会变成存储型 XSS）')

  // ⚠️ ⚠️ 必须 `:global(...)`：popper 被 teleport 到 body，scoped 的 data 属性不在
  //   它身上，写成 `.al-url-tip{...}` 会编译成 `.al-url-tip[data-v-xxx]` 而永不命中。
  //   这正是「样式写了却没生效」的那一类 bug，纯看字符串断不出来，所以这里额外
  //   断「有 :global」这一条。
  const tipRule = /:global\(\.al-url-tip\)\s*\{([^}]*)\}/.exec(style)
  yes(tipRule !== null, 'tooltip 样式用 :global(.al-url-tip)（popper 被 teleport 到 body）')
  const tipBody = tipRule?.[1] ?? ''
  yes(/font-family:[^;]*monospace/.test(tipBody), '★URL 用等宽字体（是一段代码，不是一段话）')
  yes(/word-break:\s*break-all/.test(tipBody), '★长 URL 会换行（不看不全等于没有）')
  yes(/max-width:\s*\d+px/.test(tipBody), 'tooltip 限宽（否则一行拉到屏幕外）')
  yes(/user-select:\s*text/.test(tipBody), '★鼠标能进去选中复制（原生提示做不到这件事）')
}

/* ===========================================================================
 * 3) 需求②：「重命名」升级为「编辑」弹窗
 * ========================================================================= */
console.log('\n== 3) 「编辑」弹窗（需求②） ==')
{
  // ── 3.1 入口：从 prompt 合并成一个弹窗 ────────────────────────────────────
  // 缺陷：url 型资源的地址此前**根本改不了** —— 只有「重命名」，
  //   而地址填错了只能删掉重建（丢掉引用串，模板全得改）。
  yes(!/重命名/.test(tpl), '★「重命名」按钮与文案已消失')
  yes(!/重命名/.test(code), '（对照）script 里也没有重命名流程')
  yes(/>编辑</.test(tpl), '操作列里是「编辑」按钮')
  yes(/function openEdit\(/.test(code), '编辑入口是 openEdit')

  // 必须是 dialog + form，不是 ElMessageBox.prompt：
  // prompt 只有一个输入框，塞不下「网址」；且它没有引用数警告的位置。
  yes(/<el-dialog[\s\S]{0,400}?v-model="editDialog"/.test(tpl), '编辑用 el-dialog')
  yes(/<el-form[^>]*:rules="editRules"/.test(tpl), '编辑用 el-form 且接 rules')
  yes(!/ElMessageBox/.test(view), '★不再 import/使用 ElMessageBox（prompt 已下线）')
  yes(/editFormRef\.value\.validate\(\)/.test(code), '保存前走表单校验')

  // ── 3.2 两条正则：逐字共用一份，不许各写一份 ──────────────────────────────
  // ★★ 本组最承重的一条。用户原话所在的那类缺陷是「两处各写一份正则，改一处
  //    忘了另一处」。所以判据不是「有没有那条正则」，而是
  //    **全文里这个字面量恰好出现一次** —— 出现两次就说明有人重抄了一份。
  // ⚠️ 正因为要数全文字面量，这两条扫的是**全文**（含注释）；
  //   所以源码里任何注释都不得复述这两条正则，否则计数自己就废了。
  const NAME_RE = '/^[A-Za-z0-9_\\u4e00-\\u9fa5-]{1,100}$/'
  const URL_RE = '/^https?:\\/\\/\\S+$/i'
  const countOf = (needle: string): number => view.split(needle).length - 1
  eq(countOf(NAME_RE), 1, '★名称正则全文只有一份字面量（不是重抄两处）')
  eq(countOf(URL_RE), 1, '★网址正则全文只有一份字面量（★i flag 也在这一份里）')
  // 提出来的那一份必须真的被两个弹窗的 rules 共用
  yes(/const NAME_PATTERN = \/\^\[A-Za-z0-9_/.test(code), '名称正则提成了共享常量')
  yes(/const URL_PATTERN = \/\^https\?:\\\/\\\//.test(code), '网址正则提成了共享常量')
  yes(/const urlRules: FormRules = \{[\s\S]*?pattern: NAME_PATTERN/.test(code) &&
     /const urlRules: FormRules = \{[\s\S]*?pattern: URL_PATTERN/.test(code),
     '★「添加外部链接」弹窗的 rules 用的是共享常量')
  yes(/pattern: NAME_PATTERN[\s\S]*?pattern: URL_PATTERN/.test(code.replace(
       /const urlRules[\s\S]*?\n\}\n/, '')),
     '★编辑弹窗的 rules 也从同一份常量派生（两处不会漂移）')
  // i flag 不可省这条注释也得留着（后端 _URL_RE 带 re.IGNORECASE）
  yes(/URL_PATTERN/.test(code) && /i\b/.test(/const URL_PATTERN = (\/\^https[^\n]*)/.exec(code)?.[1] ?? ''),
     '共享的网址正则保留 i flag（漏了会假拒 HTTPS:// 这种合法地址）')
  // 两条 message 文案照旧（用户已经看过这套措辞）
  // ⚠️ 扫 `scriptRaw` 而不是剥掉注释的 `code`：stripCode 的 `//` 注释规则会把
  //   网址文案里的 `http://` 当成注释起点、把后半句吃掉 —— 那条判据会变成恒假。
  yes(/只能含字母\/数字\/下划线\/连字符\/中文，1~100 字符/.test(scriptRaw), '名称校验文案不变')
  yes(/网址需以 http:\/\/ 或 https:\/\/ 开头/.test(scriptRaw), '网址校验文案不变')

  // ── 3.3 网址字段只在 url 型出现 ────────────────────────────────────────────
  // 缺陷：upload 型也渲染网址输入框 → 用户填了、提交时被后端 400 拒，
  //   而 400 文案说的是「只有外部链接能改地址」，用户完全对不上号。
  const urlItem = /<el-form-item[^>]*label="网址"[^>]*>/.exec(tpl)
  yes(urlItem !== null, '编辑弹窗有「网址」字段')
  yes(/v-if="editRow\?\.kind === 'url'"/.test(urlItem?.[0] ?? ''),
     '★网址字段被 kind === "url" 条件渲染（upload 型不得出现网址输入框）')
  yes(/prop="url"/.test(urlItem?.[0] ?? ''), '网址字段带 prop（校验才挂得上）')
  yes(/v-if="editRow\?\.kind === 'url'"[\s\S]{0,400}?:rules="editRules"/.test(tpl) ||
     /:rules="editRules"[\s\S]{0,600}?v-if="editRow\?\.kind === 'url'"/.test(tpl),
     '（前提）rules 绑定与条件渲染同处一个 dialog')

  // ── 3.4 引用数 > 0 时必须警告 ─────────────────────────────────────────────
  // 缺陷（这条是真实语义，不是 UX 偏好）：模板里存的是 `asset:<id>`，**不是地址**。
  //   改 url 等于让所有引用它的模板立刻指向新地址，mock 的下游会静默看到不同内容，
  //   而界面上没有任何变化。
  const editDialogTpl = /<el-dialog[\s\S]*?v-model="editDialog"[\s\S]*?<\/el-dialog>/.exec(tpl)?.[0] ?? ''
  yes(editDialogTpl !== '', '（前提）能定位到编辑弹窗整段')
  // ⚠️ 必须断**完整的条件表达式**，不能只断「含 ref_count > 0」：
  //   `v-if="!(editRow?.ref_count ?? 0) > 0"`（取反）也含那串字符，
  //   而它的后果恰恰相反 —— 0 个引用时反而弹警告、真正被引用的那条静悄悄。
  //   复审实测那条变异 ESCAPED，已改成整串比对。
  const warnCond = /<el-alert[\s\S]{0,240}?v-if="([^"]*)"/.exec(editDialogTpl)
  yes(warnCond !== null, '（前提）能定位到编辑弹窗里那条警告的 v-if')
  // ⚠️ 条件里必须**同时**有 `kind === 'url'` 与 `ref_count > 0`，两个都少不得：
  //   · 少了 url 那一半 → 本地上传型也弹「改网址后…」的警告，而它根本没有网址
  //     字段，用户会去找一个不存在的输入框（这是本条断言最初写成只判 ref_count
  //     时被评审打回的真实缺陷，2026-09-30 规格原文就漏了这一半）。
  //   · 少了 ref_count 那一半 → 没有下游依赖也照样警告，变成噪音，且用户学不到
  //     「什么时候真的会出事」。
  //   · 取反写法（含那两串字符但语义相反）同样要红，所以断**整串**。
  eq(warnCond?.[1], "editRow?.kind === 'url' && (editRow?.ref_count ?? 0) > 0",
     '★警告条件 = url 型 且 引用数 > 0（两个条件缺一都误报或漏报）')
  yes(/该资源被/.test(editDialogTpl) && /个响应模板引用/.test(editDialogTpl),
     '★警告文案点明「被 N 个响应模板引用」')
  yes(/改网址后它们会全部指向新地址/.test(editDialogTpl),
     '★警告说清后果（下游会静默拿到新内容）')

  // ── 3.5 保存：url 只在 url 型带上 ─────────────────────────────────────────
  // 缺陷：upload 型也把 url 塞进 body → 后端 400「只有外部链接能改地址」，
  //   用户只想改个名字却被整条拒绝。
  const save = fnBody('onSaveEdit')
  yes(save !== '', '（前提）能定位 onSaveEdit 的函数体')
  yes(/kind === 'url'/.test(save), '★保存路径里有 kind === "url" 的判断')
  yes(/\.url\s*=/.test(save), 'url 是在判断之内被赋值的（不是无条件带上）')
  // 结构上：赋值必须落在那个 if 里，而不是 if 之外
  const ifAt = save.indexOf("kind === 'url'")
  const assignAt = save.search(/\.url\s*=/)
  yes(ifAt > -1 && assignAt > ifAt, '★url 的赋值在 kind === "url" 那一支之内')
  yes(/updateAsset\(projectId\.value, editRow\.value\.id, body\)/.test(save),
     '保存走 updateAsset')
  yes(/:rules="editRules"/.test(tpl) && /editRules = computed/.test(code),
     '（前提）editRules 是按行类型派生的 computed')
  // api 层也要放行 url 字段，否则上面那个 body 类型不成立
  yes(/Partial<Pick<Asset, 'name' \| 'delivery' \| 'url'>>/.test(api),
     '★updateAsset 的 body 类型放行了 url（否则该字段被类型系统吞掉）')

  // 反馈：成功说清改了什么，失败给「请手动」类兜底
  yes(/ElMessage\.success\(/.test(save), '保存成功有 ElMessage 反馈')
  // 文案必须分两态说：只改名字说「已改名」，连网址一起改要说「名称与网址」——
  //   否则用户改了地址却只看到「已保存」，不知道到底改了哪几项。
  yes(/ElMessage\.success\(/.test(save) && /已改名/.test(save), '改名时成功文案说清改了什么')
  yes(/已更新名称与网址/.test(save), '★改了网址时成功文案点名网址（不是含糊的「已保存」）')
  yes(/ElMessage\.error\(/.test(save) && /请手动/.test(save),
     '★保存失败有「请手动」类兜底（照 AssetRefCell 的口径）')
  yes(/ElMessage\.success/.test(save) && /ElMessage\.error/.test(save),
     '成功与失败两条反馈都在（不是只挑一条）')

  // ── 3.6 不许被顺手改坏的东西 ──────────────────────────────────────────────
  const opsCol = columnOf('操作')
  yes(/v-if="canEdit"/.test(opsCol), '★操作列仍受 canEdit gate（编辑弹窗在操作列里，自然受管）')
  // 同上（f7f1ede 设计反转）：操作列不再 fixed。原 ★ 断言的意图「不许被顺手
  // 改坏」由断言其**没有** fixed 承担 —— 谁把 fixed 加回来，这条红。
  yes(!/fixed=/.test(opsCol), '★操作列不再 fixed（加回来会与主表列错位）')
  // 宽度 2026-10-10 由 200 收到 130：档位列删掉后这一列只剩 编辑 + 滑块 + 删除。
  // ⚠️ 断的是**开标签上的 width="148"**，不是「宽度变小了」——
  //   只断 `<140` 的话，写成 `width="100"`（控件挤不下、编辑/删除换行）也绿。
  yes(/label="操作"[^>]*width="148"/.test(view), '★操作列宽度是 130')
  // 三个操作控件：编辑（按钮）+ 展示滑块 + 删除（按钮）
  const opButtons = (opsCol.match(/<el-button\b/g) ?? []).length
  const opSwitches = (opsCol.match(/<el-switch\b/g) ?? []).length
  eq(opSwitches, 1, '★操作列里有且只有一个展示滑块')
  eq(opButtons + opSwitches, 3, '★操作列仍是三个操作控件（编辑 / 改展示 / 删除）')
  yes(/>编辑</.test(opsCol), '第一个是「编辑」')
  yes(/type="danger"[\s\S]*?>删除</.test(opsCol), '删除仍是 danger 且排在最后')
  // 反面对照：「资源 ID」列**不得**进 gate —— 只读用户也要能复制引用串
  const refCol = columnOf('资源 ID')
  yes(refCol !== '' && !/canEdit/.test(refCol),
     '★「资源 ID」列仍不在 canEdit 里（只读也要能复制引用串；反面对照）')
  yes(/<AssetRefCell/.test(tpl), '资源 ID 列仍用共用的 AssetRefCell')
}

/* ===========================================================================
 * 4) 需求④：两个互斥按钮 → 两态滑块
 * ========================================================================= */
console.log('\n== 4) 展示方式改两态滑块（需求④） ==')
{
  const opsCol = columnOf('操作')
  // 缺陷：两个互斥按钮（「改为下载」/「改为预览」）占掉一整行宽，且用户读到的是
  //   「现在不是预览」这种**否定式**表述，得在脑子里做一次取反才知道当前是哪个。
  yes(!/改为下载/.test(tpl), '★「改为下载」按钮已消失')
  yes(!/改为预览/.test(tpl), '★「改为预览」按钮已消失')
  yes(!/onToggleDelivery/.test(code), '（对照）toggle 函数也没了（改走滑块事件）')
  yes(/<el-switch\b/.test(opsCol), '操作列里有 el-switch')

  // 绑的是 delivery，两态值必须是后端那两个 —— 改值等于改行为，要配迁移
  yes(/:model-value="row\.delivery"/.test(opsCol), '★滑块绑的是 row.delivery')
  yes(/active-value="inline"/.test(opsCol), '★开态 = inline')
  yes(/inactive-value="attachment"/.test(opsCol), '★关态 = attachment')
  // 旁边要有文字说明当前处于哪一态（`:model-value` 是单向的，不写清就没法自查）
  yes(/active-text="预览"/.test(opsCol) && /inactive-text="下载"/.test(opsCol),
     '★两态各带文字（否则只有一个光点，用户不知道现在是哪一态）')
  yes(/@change="onDeliveryChange\(row, \$event[^"]*\)"/.test(opsCol), '切换走 onDeliveryChange')

  const onChg = fnBody('onDeliveryChange')
  yes(onChg !== '', '（前提）能定位 onDeliveryChange')
  yes(/updateAsset\(projectId\.value, row\.id, \{ delivery:/.test(onChg),
     '★切换写回后端（不是纯前端自嗨）')
  // 失败必须弹回原值：`:model-value` 是单向绑的，不重取的话开关会停在
  // 一个后端根本没存下来的错档位上（界面上显示「下载」，刷新后又变回「预览」）。
  // ⚠️ 断言「重取恰好发生一次，且不在 catch 之内」：只断「含 reload」的话，
  //   把它挪进 catch（成功路径不重取）照样绿 —— 复审实测那条变异 ESCAPED。
  const reloadCalls = (onChg.match(/reload\(/g) ?? []).length
  eq(reloadCalls, 1, '★切换后恰好重取一次（不多不少：成功与失败共用同一条路径）')
  const catchAt = onChg.indexOf('} catch')
  const reloadAt = onChg.search(/reload\(/)
  yes(catchAt > -1 && reloadAt > catchAt, '★重取在 catch 之外（失败也要重取，否则开关停在错档位）')
  // 后端 delivery 的语义不许动：取值域仍只有 inline / attachment 两个
  // 缺陷：为了做「两态」顺手在滑块里加第三态（比如「跟随模板」），
  //   而后端 delivery 列与 mock.py 的判断都没有这个值 → 存下去就静默失效。
  // ⚠️ 断的是**类型声明整行**（带 `^` 与 `；` 边界），不是「含 inline | attachment」：
  //   加了第三态的 `'inline' | 'attachment' | 'inherit'` 也含前两个
  //   —— 复审实测那条变异 ESCAPED，已收紧。
  const deliveryLine = /^export type Delivery = .*$/m.exec(api)?.[0] ?? ''
  eq(deliveryLine, "export type Delivery = 'inline' | 'attachment'",
     '★Delivery 类型仍只有 inline / attachment 两态（没加第三态）')
  yes(/active-value="inline"/.test(opsCol) && /inactive-value="attachment"/.test(opsCol) &&
     !/active-value="[^"]*\|/.test(opsCol), '滑块没有引入第三个取值')
}

// 5) 回归：`AssetRefCell` 的引用串必须响应式（2026-10-09 修的真实缺陷）
//    —— 「资源 ID」列在两个页面都由这个共用组件渲染，所以缺陷也是两页共享的。
{
  const cell = readFileSync(new URL('../src/components/workbench/AssetRefCell.vue', import.meta.url), 'utf8')

  // 缺陷本体：原先写 `const refText = \`asset:${props.id}\``。const 的一次性求值是
  //   **快照**，而 `props` 是响应式的 —— 从这个快照派生出来的常量不会跟着更新。
  //   `el-table` 的行默认按下标复用（没配 row-key），筛选后行数变、位置 0 的
  //   组件实例是被 patch 而不是重建的，于是：名字（prop="name"，响应式）更新了，
  //   而「资源 ID」那一格仍是上一行的值。
  // 为什么这不只是显示问题：`onCopy` 复制的也是那个陈值 —— 点复制会拿到**另一个
  //   资源**的引用串，粘进响应模板就返回了错的图，且用户不会怀疑复制框。
  // 实测：名字 180aaf8c… 的资源后端 id 是 4，界面显示 asset:8。
  yes(/const refText = computed\(\(\) => `asset:\$\{props\.id\}`\)/.test(cell),
     '★引用串是 computed（改成 const 会退回快照 → 筛选后显示与复制都停在上一行）')
  yes(!/const refText = `asset:/.test(stripCode(cell)),
     '★没有把派生值写成一次性求值的 const')

  // ⚠️ 必须断 `.value`：模板里 `{{ refText }}` 靠 computed 自动解包，而
  //   `onCopy` 是**函数体内**读它，不写 `.value` 拿到的是 ComputedRef 对象本身，
  //   `copyToClipboard(refObj)` 会把 "[object Object]" 复制走（或直接抛）。
  yes(/await copyToClipboard\(refText\.value\)/.test(cell),
     '★复制走的是当刻的 refText.value（漏了 .value 就复制到 ComputedRef 对象）')
  yes(/ElMessage\.success\(`资源引用 \$\{refText\.value\} 已复制`\)/.test(cell),
     '★成功文案也读 .value（否则提示里会出现 [object Object]）')

  // 反面对照：真正的 props.id 仍然要被引用。若有人「顺手优化」成把 id 存进
  //   另一个 ref 快照，上面两条会红但这条不会 —— 所以三条要一起看。
  yes(/props\.id/.test(cell), '（前提）派生确实来自 props.id')

  // 该组件被两页共用，所以两页都必须真的用它 —— 不然上面几条钉的是一个没人
  // 渲染的组件，缺陷照样复发。
  yes(view.includes('<AssetRefCell'), '（前提）资源库页用的是这个共用组件')
  const picker = readFileSync(new URL('../src/components/workbench/AssetPicker.vue', import.meta.url), 'utf8')
  yes(picker.includes('<AssetRefCell'), '（前提）「选择资源」弹窗用的也是同一个组件')
}

/* ===========================================================================
 * 6) 2026-10-10 改版：页头排版 / 筛选「点了才查」/ 配额层级 / 删「展示」列
 * ========================================================================= */
console.log('\n== 6) 资源库页改版：页头 + 筛选行 + 配额 + 操作列（2026-10-10） ==')
{
  /**
   * 剥掉**全部**注释（HTML 注释 + 块注释）后的全文。
   *
   * ⚠️ 为什么不能只用 stripTpl：本轮在页头、筛选行、档位列三处都写了
   *   「为什么这么改」的长注释，里面**必然**出现被删掉的东西的字面名
   *   （`.al-title` / 「刷新」/ 「展示」列 / @change="applyFilters()"）。
   *   只剥模板注释的话，下列所有否定式守卫都会把**解释**当成**残留**而恒假。
   */
  const naked = stripTpl(view).replace(/\/\*[\s\S]*?\*\//g, '')

  // ── 6.1 页头：2026-10-10 三轮改走统一骨架 .mp-*，描述已移除 ────────────
  // ⚠️ 本组原先是「改用全局 page-header 三件套 + 上下堆叠」——那次改版解决的是
  //   「三套标题规格并存」，但 .page-header 那套骨架只覆盖了标题，筛选区/操作栏/
  //   表格容器仍是各页各写。三轮换成 .mp-* 统一骨架后，本组判据跟着改：
  //   标题类从 .page-title 变 .mp-title，副标题**整条删除**（用户：「把页面
  //   描述去掉，没什么用」）。
  yes(/<div class="mp-sec mp-head">/.test(tpl), '★页头用统一骨架 div.mp-sec.mp-head')
  yes(/<h1 class="mp-title">资源库<\/h1>/.test(tpl), '★标题是 <h1 class="mp-title">')
  yes(!/page-subtitle/.test(tpl), '★副标题已移除（页面描述按需求删除）')
  yes(!/上传一次，响应模板多处引用/.test(naked),
     '★那句描述没有漂到别处（删就删干净，不留半截说明）')
  // ⚠️ 四个旧类必须**模板与样式都没有**：只查 class="..." 的话，
  //   把 .al-title 从模板删了却把样式留在 scoped 里（死样式）也绿。
  for (const gone of ['al-head', 'al-title-row', 'al-title', 'al-hint']) {
    yes(!new RegExp(`class="[^"]*\\b${gone}\\b`).test(naked) &&
       !new RegExp(`\\.${gone}\\s*[,{]`).test(naked),
       `★旧类 ${gone} 已彻底消失（模板用法与样式定义都没有）`)
  }
  // ⚠️ .al-actions 是**被这次改动删掉**的类：上传 / 添加外部链接两个按钮
  //   已搬进查询栏右侧的 .mp-acts（图 3 决定：查询、重置、新增都在查询栏）。
  //   必须双向都断 —— 只断定义的话，模板里留着 class="al-actions" 照样绿，
  //   而那一组会整条掉样式（gap / flex 全没）。
  yes(!/al-actions/.test(naked), '★.al-actions 定义与用法都已删（按钮搬进 .mp-acts）')
  // ⚠️ 类名判据断前缀而不是全等：现在是 class="mp-acts mp-acts--wide"
  //    （--wide 表示 3 个按钮横跨 2 列），写死全等会漏。
  yes(/class="mp-acts[^"]*"[\s\S]*?上传文件[\s\S]*?添加外部链接/.test(tpl),
     '（防误伤）上传文件 / 添加外部链接都搬到了 .mp-acts 里（没被删掉）')
  yes(/class="mp-acts mp-acts--wide"/.test(tpl),
     '★资源库按钮组带 --wide（3 个按钮横跨 2 列，1 列装不下会折行）')
  yes(/class="mp-grid mp-grid-fixed"/.test(tpl),
     '★查询栏栅格用统一的 mp-grid-fixed（五页同一套列基准）')

  // ── 6.2 「刷新」按钮下线 ────────────────────────────────────────────────
  // 缺陷：页头三个按钮里「刷新」的动作与筛选行新增的「查询」「重置」完全重合，
  //   摆在那儿只会让人分不清「刷新」和「查询」到底差在哪（其实不差）。
  yes(!/>\s*刷新\s*</.test(tpl), '★「刷新」按钮已消失')
  yes(!/<refresh\s*\/>/.test(tpl), '★refresh 图标也不再出现（重置按钮用的是 refresh-left）')
  // ⚠️ reload 本身不许被顺手删掉：分页器、上传后、删除后、切换档位后都还在调它，
  //   「刷新按钮没了」不等于「列表不再刷新」。
  yes(/function reload\(/.test(code) && /@current-change="reload"/.test(tpl) &&
     /void reload\(1\)/.test(code),
     '（防误伤）reload 仍在被分页器/查询/重置调用，不是跟着按钮一起删了')

  // ── 6.3 「查询」「重置」两个按钮 ─────────────────────────────────────────
  // ⚠️ 用「整枚元素」而不是全文匹配：`.includes('<span>查询</span>')` 只能证明
  //   界面上有那两个字，证明不了**这枚按钮**绑了 applyFilters。
  const buttons = [...tpl.matchAll(/<el-button\b[^>]*>[\s\S]*?<\/el-button>/g)].map((m) => m[0])
  const btnWithText = (text: string): string =>
    buttons.find((b) => b.includes(`<span>${text}</span>`)) ?? ''

  const queryBtn = btnWithText('查询')
  yes(queryBtn !== '', '（前提）能定位到「查询」按钮')
  yes(/type="primary"/.test(queryBtn), '「查询」是主按钮（筛选区只有一个主动作）')
  yes(/@click="applyFilters\(\)"/.test(queryBtn),
     '★「查询」调 applyFilters（剥掉这条绑定它就是个死装饰，点了没反应）')
  // ⚡ 已改（2026-10-10 对抗审计 D 项）：size="small" 给 24px 高，与 32px 的输入框不等高、
  //   基线错位 4px。logs/audit 两页都是 32px，「参考调用日志」在这一条上就是参考 32px。
  yes(!/size="small"/.test(queryBtn), '★「查询」不用 size="small"（32px 与输入框同高、基线对齐）')
  yes(/:loading="loading"/.test(queryBtn), '「查询」带 loading（连点不会并发打请求）')

  const resetBtn = btnWithText('重置')
  yes(resetBtn !== '', '（前提）能定位到「重置」按钮')
  yes(/@click="onResetFilters"/.test(resetBtn), '★「重置」调 onResetFilters')
  yes(!/type="primary"/.test(resetBtn), '「重置」不是主按钮（两个主按钮会互相抢焦点）')
  yes(/<refresh-left\s*\/>/.test(resetBtn), '「重置」用 refresh-left 图标')
  yes(!/size="small"/.test(resetBtn), '★「重置」也不用 size="small"（与「查询」同档）')

  // ── 6.4 触发规则表（2026-10-10 用户确认「点了才查」）─────────────────────
  // ⚠️ 2026-10-10 三轮：el-form + .page-filters 那套已换成 div.mp-query 骨架。
  //   label 不再借 el-form-item 的 label 位，改由 .mp-fld 自带的
  //   <span class="mp-fld-l"> 承担 —— 所以 label-width="72px" 与「轨宽抬到
  //   272 给 label 让位」这两件事**都不复存在**（272 那条覆盖本是给 el-form-item
  //   的 label 位补位的，没有 label 位就不需要补）。
  const queryTpl = /<div class="mp-sec mp-query">[\s\S]*?<\/form>/.exec(tpl)?.[0] ?? ''
  yes(queryTpl !== '', '（前提）能定位到查询栏 div.mp-sec.mp-query 整段')
  // ⚠️ 2026-10-10：前置的「查询栏」label 已移除（用户看原型后决定去掉）。
  yes(!/mp-query-label/.test(queryTpl), '★查询栏无前置标题 label（已按需求移除）')
  // ⚡ 补强（对抗审计 G2）：`@submit.prevent` 没有断言。去掉后 162/162 全绿。
  //   渲染成真 <form>：一旦被加上 submit 按钮，Enter 会同时「查」和「提交表单」
  //   → 页面刷新/跳转，用户看到的是「列表被冲掉」。
  yes(/<form class="mp-query-body" @submit\.prevent="applyFilters\(\)">/.test(queryTpl),
     '★查询栏是 <form @submit.prevent="applyFilters()">（任意输入框回车即查）')
  // ⚡ 对抗审计 #2 的「两页都带 label」这条**保留**，只是换成新写法的判据
  // ⚠️ 断前缀：现在是 class="mp-grid mp-grid-fixed"（五页统一列基准的标记类）
  yes(/class="mp-grid[^"]*"/.test(queryTpl), '★筛选项栅格用全局 .mp-grid')
  for (const lab of ['\u8d44\u6e90\u540d', '\u7c7b\u578b', '\u8d44\u6e90 ID']) {
    yes(new RegExp(`<span class="mp-fld-l">${lab}<\/span>`).test(queryTpl),
       `★筛选项「${lab}」带 label（不只是 placeholder）`)
  }
  // ⚠️ 2026-10-10 起这两个动作合成一枚 el-dropdown 混合按钮「新增」（用户要求：
  //   顺序 查询→重置→新增，且新增样式与全局变量的「+ 新建变量」一致）。
  //   所以判据从「两个 <span> 并列」改成「一个下拉里两项」。
  yes(/<span>新增<\/span>/.test(queryTpl), '★查询栏有「新增」按钮')
  yes(/@command="onAddCommand"/.test(queryTpl), '★「新增」是 el-dropdown 且绑 onAddCommand')
  // 两项必须都在下拉菜单里（不是只留了一个）
  yes(/command="upload"[\s\S]{0,200}上传文件/.test(queryTpl), '★下拉第一项是上传文件')
  yes(/command="url"[\s\S]{0,200}添加外部链接/.test(queryTpl), '★下拉第二项是添加外部链接')
  // 顺序：查询 → 重置 → 新增（原来两个新增动作排在查询/重置之前）
  const at = (t: string) => queryTpl.indexOf(`<span>${t}</span>`)
  const q = at('查询'), r = at('重置'), a = at('新增')
  yes(q > -1 && r > q && a > r, '★按钮顺序是 查询 → 重置 → 新增')
  // 新增必须是 primary plain（浅色底）而不是实心 —— 实心 primary 是「查询」的
  const addBtn = (() => {
    const at2 = queryTpl.indexOf('<span>新增</span>')
    return at2 < 0 ? '' : queryTpl.slice(queryTpl.lastIndexOf('<el-button', at2), at2)
  })()
  yes(/type="primary"\s+plain/.test(addBtn), '★「新增」是 primary plain（不与「查询」抢主按钮）')
  // 上传改成命令式：不能再让 el-upload 包着按钮（按钮被 dropdown 接管）
  yes(!/<el-upload[^>]*>[\s\S]{0,400}?<el-button/.test(queryTpl),
     '★el-upload 不再包着按钮（混合按钮的点击被 dropdown 接管，只能命令式触发）')
  // ⚡ 2026-10-11 回归修复：载体从 el-upload 换成**原生隐藏 input**。
  //   缺陷（根因已对 element-plus 2.14.2 源码实证，不是猜的）：
  //   · `use-handlers.mjs:87` 的 submit() 是
  //     `uploadFiles.value.filter(({status}) => status === 'ready').forEach(...)`
  //     —— 它**不打开文件框**，只把已在 EP 内部列表里的文件重传一遍；
  //   · 而 `:before-upload` 返回 false 时，EP 在
  //     `upload-content.vue_vue_type_script_setup_true_lang.mjs:63` 走
  //     `props.onRemove(rawFile); return`，文件被踢出列表；
  //   · 于是 submit() 过滤结果是空数组 = 空操作，用户点「上传文件」没反应。
  //   （载体还被藏成 0×0 + pointer-events:none，用户也没法直接点它选文件。）
  //   原生 input 没有这层内部状态机，脚本 click() 直接开文件框。
  yes(!/<el-upload/.test(naked), '★el-upload 整块删掉（不依赖 EP 的 submit() 内部实现）')
  yes(!/al-upload-hidden/.test(naked),
     '★.al-upload-hidden 的样式定义与模板用法都已删（死样式会骗过"删干净"）')
  // 原生载体必须真的在那儿：type=file + multiple + change 绑定 + ref
  yes(/<input[^>]*type="file"[^>]*multiple[^>]*@change="onFilesPicked"/.test(tpl),
     '★有原生隐藏 file input 载体（type=file + multiple + @change 绑定）')
  yes(/ref="fileInput"/.test(tpl), '★原生 input 带 ref="fileInput"（供 onAddCommand 命令式点击）')
  yes(/function onAddCommand/.test(code), '★onAddCommand 已实现（不是空壳下拉）')
  const addFn = fnBody('onAddCommand')
  yes(addFn !== '', '（前提）能定位 onAddCommand 的函数体')
  yes(/openUrlDialog\(\)/.test(addFn), '★url 分支调 openUrlDialog')
  yes(/fileInput\.value\?\.click\(\)/.test(addFn),
     '★upload 分支走 fileInput.value?.click()（命令式打开文件框）')
  // ⚠️ 队列逻辑不许跟着载体一起丢：选完文件仍要入队 + drainQueue 逐个串行传
  //   （一次传一整批的话，超限/超大小的错误文案说不清是哪个文件）。
  yes(/queue\.push\(/.test(code) && /function drainQueue\(/.test(code) &&
     /while \(queue\.length\)/.test(code),
     '（防误伤）入队 + drainQueue 逐个传的队列逻辑还在（不是直接上传了事）')
  yes(/input\.value = ''/.test(code),
     '★选完清空 input.value（不清则同一个文件第二次选不触发 change）')
  // 表格滚动容器：宽表格在容器内横向滚，而不是被 .app-main 裁掉
  yes(/class="mp-sec mp-tbl-scroll"/.test(tpl), '★表格外包 .mp-tbl-scroll（窄屏横向滚，不被裁）')
  // ⚠️ 取「开标签」再判 @change：只断全文没有 `@change` 的话，
  //   断的是整个筛选区，某个无关的 @change（比如将来加的别的控件）也能糊弄过去；
  //   反过来只看开标签又漏掉 `:change` 之类改写。这里两者都断。
  const kindSelTag = /<el-select\b[^>]*>/.exec(queryTpl)?.[0] ?? ''
  yes(/v-model="kindFilter"/.test(kindSelTag), '（前提）类型下拉仍绑 kindFilter')
  yes(!/@change/.test(kindSelTag),
     '★类型下拉不再自动查（改下拉与改字行为必须一致，否则用户猜不出列表对应哪组条件）')
  // clear 原来也查 —— 现在条件已空，等点查询
  yes(!/@clear=/.test(queryTpl), '★✕ clear 不再触发查询（三个条件都没绑 clear）')
  // Enter 快捷键：用户明确要保留。三轮改法 —— 不再逐个输入框挂
  //   @keyup.enter（原来两处：名称框 / ID 框），改成 `<form @submit.prevent>`
  //   包住整个查询栏：任何一个输入框里回车都会 submit。这样新增筛选项时
  //   不用记得再补一条，漏补就是「有的框能回车、有的不能」。
  //   ⚠️ 判据因此从「数 @keyup.enter 的个数」变成「form 上必须有
  //   @submit.prevent 且 onQuery 入口还在」—— 前者在新写法下恒 0。
  eq((queryTpl.match(/@keyup\.enter=/g) ?? []).length, 0,
     '★不再逐个输入框挂 @keyup.enter（改由 form 的 @submit.prevent 统一兜住）')
  yes(/@submit\.prevent="applyFilters\(\)"/.test(queryTpl),
     '★form 带 @submit.prevent="applyFilters()"（回车即查，且不会真的提交表单）')
  yes(!/@change="applyFilters/.test(queryTpl) && !/@clear="applyFilters/.test(queryTpl),
     '（对照）筛选行里没有第二个自动触发入口（多一个就等于规则表失守）')
  // 按钮组是普通栅格项：不许 `grid-column: 1 / -1` 独占整行 ——
  // LogListView 为此踩过坑（600~1600px 之间按钮与条件同行、中间留大片空白）。
  yes(!/grid-column/.test(style), '按钮组没被写成独占整行（grid-column）')

  // ── 6.5 onResetFilters 的形状 ──────────────────────────────────────────
  const reset = fnBody('onResetFilters')
  yes(reset !== '', '（前提）能定位 onResetFilters')
  yes(/keyword\.value = ''/.test(reset), '★重置清空 keyword')
  yes(/kindFilter\.value = ''/.test(reset), '★重置清空 kindFilter')
  yes(/assetIdRaw\.value = ''/.test(reset), '★重置清空 assetIdRaw')
  yes(/idError\.value = ''/.test(reset), '★重置清掉 idError（校验态也要复位）')
  // ⚠️ 这一条规格 §3.3 的清单里漏了，而漏了就是一个真实的缺陷：
  //   reload() 读的是 assetIdFilter（校验通过后那个 number），不是输入框的字符串。
  //   只清 assetIdRaw 的话，「重置」之后三个框看着都空了，列表却仍按旧 id 过滤 ——
  //   用户没地方找错，也没法把那个 id 再敲回去解除。
  yes(/assetIdFilter\.value = null/.test(reset), '★重置也清 assetIdFilter（reload 读的是它，不是输入框）')
  yes(/reload\(1\)/.test(reset), '★重置后回第 1 页重取')
  yes(reset.indexOf('reload(1)') > reset.indexOf('assetIdFilter.value = null'),
     '★先清条件再重取（顺序反了就是拿旧条件查一遍再清，等于没重置）')

  // ── 6.6 ID 校验时机：从「输入时」挪到「点查询时」 ─────────────────────────
  const apply = fnBody('applyFilters')
  yes(apply !== '', '（前提）能定位 applyFilters')
  yes(/parseAssetIdFilter\(assetIdRaw\.value\)/.test(apply), 'applyFilters 入口做 ID 校验')
  // ⚠️ 断**分支里有 return**，不是只断「if (!res.ok) 出现在 reload 之前」——
  //   变异测试实测：`if (!res.ok) idError.value = res.message`（去掉 return，
  //   于是非法 id 也照样发请求、后端回 422）那条 ESCAPED，已改成断分支体。
  const guard = /if \(!res\.ok\) \{([\s\S]*?)\n\s*\}/.exec(apply)?.[1] ?? ''
  yes(guard !== '', '（前提）能定位非法 id 的那个分支')
  yes(/\breturn\b/.test(guard), '★非法 id 的分支里就地 return（不发请求，等后端回 422）')
  yes(/idError\.value = res\.message/.test(guard), '非法时照旧显示 idError')
  yes(!/assetIdFilter\.value = res\.value/.test(guard),
     '（对照）非法时不写 assetIdFilter（否则上一次的 id 会顶着新条件继续筛）')
  const badAt = apply.indexOf('if (!res.ok)')
  const reloadAt = apply.search(/reload\(/)
  yes(badAt > -1 && reloadAt > badAt, '★校验整段在 reload 之前')
  // 校验通过的那一侧必须真的把值落进 assetIdFilter —— 否则 ID 框填了也不筛
  yes(/assetIdFilter\.value = res\.value/.test(apply), '★校验通过时写进 assetIdFilter（ID 框真会筛）')
  // 断「全篇只有一处」：把校验挪回输入事件（watch / @input）会多出一处调用，
  // 于是「填到一半就红着提示不是数字」的旧缺陷复发。
  eq((code.match(/parseAssetIdFilter\(/g) ?? []).length, 1,
     '★ID 校验只在 applyFilters 一处（没被挪回输入时——填一半不该红）')

  // ── 6.7 配额：2026-10-10 三轮从「一整条 <p>」收进页头右侧小号计量条 ────
  // 原判据断的是 `<p class="al-quota-hint">` 那一整行。三轮后它不再是独立
  // 一行，而是 .mp-head-r 里的一个 <span class="al-quota-inline"> ——
  // 常驻占一行宽度、和标题抢视觉权重这个问题，靠「收进页头右侧」解决。
  const quotaSpan = /<span class="al-quota-inline">[\s\S]*?<\/span>/.exec(tpl)?.[0] ?? ''
  yes(quotaSpan !== '', '（前提）能定位常态配额（.al-quota-inline）')
  yes(/{{ quotaText }}/.test(quotaSpan), '配额仍显示「已用 / 上限」')
  yes(/<el-tooltip[^>]*content="[^"]*按原始字节[^"]*"/.test(quotaSpan),
     '★×1.33 的口径说明仍在 el-tooltip 里（不常驻占宽度）')
  yes(/content="[^"]*×1\.33/.test(quotaSpan), '★tooltip 里仍写着 ×1.33（信息不许丢）')
  yes(/<info-filled\s*\/>/.test(quotaSpan), '用 info 图标做悬浮触发区')
  yes(!/<span class="al-quota-note">（/.test(tpl),
     '★口径说明不再以正文形式常驻（那等于没搬，仍在抢注意力）')
  const quotaRule = /\.al-quota-inline\s*\{([^}]*)\}/.exec(style)?.[1] ?? ''
  yes(quotaRule !== '', '（前提）定位得到 .al-quota-inline 的样式')
  yes(/font-size:\s*12px/.test(quotaRule), '配额 12px（次级信息，不与页头标题同档）')
  yes(/--mp-color-text-secondary/.test(quotaRule), '★配额用 text-secondary')
  yes(/white-space:\s*nowrap/.test(quotaRule), '★配额不折行（折行会把页头撑高）')
  // 防误伤：超限是要人处理的事，仍走红色告警（且现在在查询栏上方独立一块）
  yes(/<el-alert\s+type="error"[\s\S]{0,200}?v-if="overQuota"/.test(tpl) ||
     /v-if="overQuota"[\s\S]{0,200}?type="error"/.test(tpl),
     '★超限仍是 el-alert error（没被顺手降级成普通文字）')
  yes(/class="mp-sec al-quota-sec"/.test(tpl),
     '★超限告警在独立的 .mp-sec 块里（不与常态计量条抢同一行）')

  // ── 6.8 表格：删掉「展示」列，操作列收窄 ───────────────────────────────
  yes(!/label="展示"/.test(tpl),
     '★「展示」列已删除（同一信息显示两遍的根因就是它与操作列的滑块）')
  // ⚠️ 规格 §4 的判据写的是 `width="1[0-4][0-9]"`（≤140）—— 那条太松：
  //   `width="100"` 也满足，而 100 装不下 编辑(32)+滑块(40)+删除(32)+间距，
  //   控件会挤到换行。这里钉**确切值** 130，与 spec §3.5 的宽度依据一致。
  yes(/label="操作"[^>]*width="148"/.test(view), '★操作列宽度恰好 130')
  // 删列时最容易连带删掉的是滑块 —— 所以这里重新钉一遍它的六个要件
  yes(/active-value="inline"/.test(columnOf('操作')) &&
     /inactive-value="attachment"/.test(columnOf('操作')) &&
     /inline-prompt/.test(columnOf('操作')) &&
     /active-text="预览"/.test(columnOf('操作')) &&
     /inactive-text="下载"/.test(columnOf('操作')) &&
     /@change="onDeliveryChange\(row, \$event/.test(columnOf('操作')),
     '★滑块一字未动（两态值 / inline-prompt / 两态文案 / @change 全在）')
  // 反面对照：档位不许退回成只读 tag —— 那样就是「同一信息显示两遍」的复发
  yes(!/<el-tag/.test(columnOf('操作')), '操作列里没有只读 tag（档位不再显示两遍）')
  // 防误伤（规格 §3.6 列的四条，一并钉住）
  yes(/label="资源 ID" width="136"/.test(tpl), '（防误伤）「资源 ID」列宽仍是 136')
  yes(/row-key="id"/.test(tpl), '（防误伤）表格仍是 row-key="id"')
  yes(/data-testid="al-id-error"/.test(tpl), '（防误伤）ID 错误的 E2E 选择器仍在')
  yes(!/canEdit/.test(columnOf('资源 ID')), '（防误伤）「资源 ID」列仍不进 canEdit gate')
  yes(/class="mp-sec mp-pager"/.test(tpl) && /el-pagination/.test(tpl),
     '（防误伤）分页器仍在（走全局 .mp-pager）')
  yes(!/al-page-bar/.test(naked), '★.al-page-bar 定义与用法都已删（分页改走 .mp-pager）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')