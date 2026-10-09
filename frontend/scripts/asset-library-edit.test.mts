/**
 * 资源库页本轮改动的源码形状断言（2026-10-09）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/asset-library-edit.test.mts
 * 预期末行「全部通过」，退出码 0。
 *
 * ============================== 断言清单（5 组 / 96 条）==============================
 *   1) 需求①「MIME → 文件格式」：列改名 + url 型走 `—` 分支 + 其余 9 列没被改坏
 *   2) 需求③「URL 悬浮看全地址」：原生 title 换成 el-tooltip，链接功能仍在
 *   3) 需求②「重命名 → 编辑弹窗」：dialog/form、两条正则逐字共用一份、引用数警告、
 *      url 只在 url 型下发、失败有兜底、操作列仍是三个控件 + 只读 gate 不变
 *   4) 需求④「两个互斥按钮 → 两态滑块」
 *   5) 回归：`AssetRefCell` 的引用串必须响应式（2026-10-09 修的 stale-const 缺陷）
 *
 * 本文件做过**变异测试**（临时脚本，跑在 /tmp 的沙盒副本上，绝不改工作区）：
 * 49 个变异全被捕获。已修的四条恒真/过窄判据在下面各自标了「实测 ESCAPED」：
 * ①`ref_count > 0` 断成子串匹配 → 取反的写法照样含那串字符；
 * ②`Delivery` 类型断「含 inline | attachment」→ 加第三态照样含；
 * ③切换后重取只断「含 reload」→ 挪进 catch（成功路径不重取）照样绿；
 * ④网址校验文案扫「剥掉注释后的代码」→ `http://` 被当注释起点、文案后半句被吃掉。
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
  const at = view.indexOf(`label="${label}"`)
  if (at < 0) return ''
  const next = view.indexOf('<el-table-column', at + 1)
  const end = next < 0 ? view.indexOf('</el-table>', at) : next
  return view.slice(view.lastIndexOf('<el-table-column', at), end)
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
  const columns = [...view.matchAll(/<el-table-column\b([^>]*)>/g)].map((m) => {
    const attrs = m[1] ?? ''
    const pick = (n: string) => new RegExp(`${n}="([^"]*)"`).exec(attrs)?.[1] ?? ''
    // ⚠️ 必须先取 min-width：`width="([^"]*)"` 也会在 `min-width="160"` 里命中
    const minWidth = pick('min-width')
    return {
      label: pick('label'),
      width: minWidth ? '' : pick('width'),
      minWidth,
      fixed: pick('fixed'),
    }
  })
  eq(columns.map((c) => c.label),
     ['预览', '名称', '资源 ID', '类型', '文件格式', '大小', '尺寸', '引用', '展示', '操作'],
     '★十列的 label 与顺序完全不变（只把 MIME 换成文件格式）')
  eq(columns.map((c) => c.width || (c.minWidth ? `min ${c.minWidth}` : '')),
     ['72', 'min 160', '136', '110', '120', '96', '96', '76', '86', '200'],
     '★十列的宽度逐一不变（只有「文件格式」从 150 收到 120）')
  eq(columns.filter((c) => c.fixed === 'right').map((c) => c.label), ['操作'],
     '只有「操作」列是固定右侧（其余九列都没被加上 fixed）')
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
  yes(/fixed="right"/.test(opsCol), '★操作列仍 fixed="right"')
  yes(/width="200"/.test(opsCol), '★操作列宽度仍是 200')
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

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')