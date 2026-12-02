/**
 * 「选择资源」弹窗的两处展示改动的源码形状断言（AssetPicker.vue）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/asset-picker-cols.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。
 *
 * ============================ 断言清单（4 组 / 48 条）===========================
 *   1) 新增「文件格式」列（位置 / 取值 / url 分支 / show-overflow-tooltip 接线）
 *   2) 弹窗加宽到 800px
 *   3) 原有 6 列的宽度一个都没被削减 + 7 列合计放得进内容区（回归钉）
 *   4) url 型图标的 URL 悬浮提示（el-tooltip 而非原生 title / 可选中 /
 *      :global / 只悬浮不做链接 / 只挂 url 分支）
 *   + 末尾 2 条自校验（声明条数与本文件实测一致，防止清单漂移）
 *
 * ⚠️⚠️ **本文件的能力边界（与「更严」无关，只与「它管得到什么」有关）**
 *
 *   1) `AssetPicker.vue` 在本运行器里**无法 import** —— `scripts/` 下没有 SFC
 *      编译器（无 vite / 无 vue plugin），`<script setup>` 挂不上组件树。
 *      所以这里全部是 **`readFileSync` + 正则的源码形状断言**。
 *   2) 形状断言**只**说明源码里写着这些字符串，**管不到运行时**：
 *      - 不证明 tooltip 在浏览器里真的弹得出来（那要看 `el-icon`/`el-tooltip`
 *        的挂载元素是否真收到鼠标事件，以及 teleport 后的 popper 层级）；
 *      - 不证明 `show-overflow-tooltip` 在 slot 下真的生效；
 *      - 不证明 744px 的列宽真的没有横向滚动条；
 *      - 一条绑定换个写法（拆成子函数、换 prop 名）就可能骗过它。
 *      这三条的运行时判据在**浏览器活体验收**（主工作区 5173），不在这里。
 *   3) 因此本文件只当**回归钉**：把「这一版刻意做的决定」钉在不会因为一次
 *      重构而静默消失的地方。它不是这两处改动的**证明**，是它们的**护栏**。
 *   （同样的局限声明在 `asset-library.test.mts` 第 11 组开头的先例里。）
 *
 * 与 `asset-library.test.mts` 的分工：那一份管 `utils/assetLibrary.ts` 的
 * **行为**（import 真函数跑），并顺带钉两页的接线；本文件只管
 * `AssetPicker.vue` 这个 SFC 里的**形状**，两边不重复。
 * ===========================================================================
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

const pickerSrc = readFileSync(
  new URL('../src/components/workbench/AssetPicker.vue', import.meta.url), 'utf8')

/** 剥掉 HTML 注释后的模板段。
 *  ⚠️ 必须剥：否则「在注释里写下 `title=` / `@click.stop` 就能把否定式守卫骗绿」。
 *    这一点在本仓库已经被坑过四次（见 asset-library.test.mts 的 9f / clearPreview
 *    注释：M-A2 变异 ESCAPED 就是靠一��同文字的注释）。 */
const pickerTpl = pickerSrc.slice(0, pickerSrc.indexOf('<script setup'))
  .replace(/<!--[\s\S]*?-->/g, '')
/** 表格本体（`<el-table` … `</el-table>`）：列断言只在这一段里找。
 *  ⚠️ 同样要剥注释：模板里那一大段解释「为什么不做成链接」的注释里写着
 *    `@click.stop` —— 不剥的话，下面「图标上没有 @click」那条会被**自己的注释**
 *    判红（同 asset-library.test.mts 的 M-A2 变异：靠一句同文字的注释骗过判据）。 */
const tableAt = pickerSrc.indexOf('<el-table')
const tableEndAt = pickerSrc.indexOf('</el-table>')
const table = tableAt < 0 || tableEndAt < 0
  ? ''
  : pickerSrc.slice(tableAt, tableEndAt).replace(/<!--[\s\S]*?-->/g, '')
/** 全部样式段（scoped + 非 scoped 都要扫：popper 挂在 body 下，只能靠非 scoped 那段） */
const pickerStyle = pickerSrc.slice(pickerSrc.indexOf('<style'))

/**
 * 把表格切成「每个 `<el-table-column` 一段」。
 *
 * ⚠️ 起点必须回退到开标签本身、终点取到**下一个** `<el-table-column` 或 `</el-table>`：
 *   只从标签属性起取，写在开标签上的属性（`show-overflow-tooltip`、`width`）
 *   会整个落在片段之外，那是最自然的一种写法（`asset-library.test.mts` 第 11 组
 *   的 `columnOf` 就是因为这个漏过一条 `v-if="canEdit"` 才补的回退）。
 */
const columnBlocks: string[] = (() => {
  if (!table) return []
  const out: string[] = []
  let idx = 0
  for (;;) {
    const at = table.indexOf('<el-table-column', idx)
    if (at < 0) break
    const next = table.indexOf('<el-table-column', at + 1)
    out.push(table.slice(at, next < 0 ? table.length : next))
    idx = at + 1
  }
  return out
})()

/**
 * 列标签定位器（正则，按列名取）。
 *
 * ⚠️ 2026-10-29（i18n 迁移）后标签不再是中文字面量，而是
 * `:label="t('assets.xxx')"`。所以这里**两种写法都认**：
 * 命中目录键写法或旧字面量都算 —— 旧写法留着是为了回滚时本文件仍可用。
 * 定位器写错（两条都不命中）不会静默过关：openTagOf 返回空串，
 * widthOf 返回 null，随后 `eq(null, 110)` 直接红。
 */
const LABEL = {
  icon: /label=""/,
  name: /:label="t\('assets\.fieldName'\)"|label="名称"/,
  id: /:label="t\('assets\.idPlaceholder'\)"|label="资源 ID"/,
  kind: /:label="t\('assets\.colKind'\)"|label="类型"/,
  format: /:label="t\('assets\.colFormat'\)"|label="文件格式"/,
  size: /:label="t\('assets\.colSize'\)"|label="大小"/,
  refs: /:label="t\('assets\.colRefs'\)"|label="引用"/,
}
/** 取某列的**开标签**（`>` 之前的第一个），属性断言只看它 */
function openTagOf(label: RegExp): string {
  const blk = columnBlocks.find((b) => label.test(b)) ?? ''
  const gt = blk.indexOf('>')
  return gt < 0 ? '' : blk.slice(0, gt)
}
/** 取某列的**整段**（含插槽内容） */
function blockOf(label: RegExp): string {
  return columnBlocks.find((b) => label.test(b)) ?? ''
}
/** 取某列开标签上的 width / min-width（数字）；取不到返回 null（让断言红而不是静默过） */
function widthOf(label: RegExp): number | null {
  const tag = openTagOf(label)
  const m = /(?:^|\s)(?:min-)?width="(\d+)"/.exec(tag)
  return m ? Number(m[1]) : null
}

console.log('\n== 1) 新增「文件格式」列 ==')
{
  // 缺陷（需求①）：弹窗里看不到素材的 mime，用户挑图只能靠猜扩展名。
  yes(columnBlocks.some((b) => LABEL.format.test(b)),
     '★弹窗有「文件格式」列（看不到 mime → 用户挑素材只能靠猜扩展名）')

  // 缺陷：位置错了就成了「类型 / 大小 / 文件格式」—— mime 是类型的补充说明，
  //   夹在大小和类型之间会被读成另一维度；放到最后则紧贴「引用」这列无关信息。
  const atType = table.search(LABEL.kind)
  const atFmt = table.search(LABEL.format)
  const atSize = table.search(LABEL.size)
  yes(atType > -1 && atFmt > atType,
     '★「文件格式」列排在「类型」之后（mime 是类型的补充，不该插在类型前面）')
  yes(atSize > -1 && atFmt < atSize,
     '★「文件格式」列排在「大小」之前（否则「大小」与 mime 被拆成两段读）')

  // 缺陷：宽度不是 110 → 加宽后的 800px 弹窗装不下 7 列，出现横向滚动条。
  //   这里钉的是**具体值**：只断「有个 width」的话，改成 60px 也照样绿。
  eq(widthOf(LABEL.format), 110, '★「文件格式」列宽 110（钉住具体值，不是「有个宽度」）')
  // 反面：用了 min-width 就会去抢「名称」的余量，窄屏下名称被挤扁
  yes(!/min-width/.test(openTagOf(LABEL.format)),
     '★「文件格式」列用固定 width 而非 min-width（不抢「名称」的余量）')

  // 缺陷：列渲染的是 `row.url` 而不是 `row.mime` → 这一列显示的是地址不是格式。
  const fmtBlock = blockOf(LABEL.format)
  yes(fmtBlock !== '', '（前提）能定位「文件格式」列的整段源码')
  yes(/row\.mime/.test(fmtBlock),
     '★该列渲染的是 row.mime（不是 row.url —— 那是地址不是格式）')
  yes(!/row\.url/.test(fmtBlock),
     '★该列不出现 row.url（两列各说各的，不串内容）')

  // ★★★ 本轮最要紧的一条（需求①的第二半）：
  //   URL 型资源的 mime **恒为 application/octet-stream** —— 后端
  //   `create_url_asset` 硬编码，注释写明「URL 型不存字节，mime 没有嗅探依据」。
  //   直接渲染 row.mime 就是**把一个没有依据的值当成事实展示**，比不显示更糟：
  //   用户会以为那就是对方的 Content-Type。同一个文件的「大小」列已经对 url 型
  //   显示 `—` 了，本列必须照同一口径。
  yes(/row\.kind\s*===\s*'url'\s*\?\s*'—'/.test(fmtBlock),
     '★★url 型走 `—` 分支（mime 恒为 octet-stream，显示它就是误导）')
  yes(/row\.kind\s*===\s*'url'/.test(fmtBlock) && /'—'/.test(fmtBlock),
     '★★分支判据是 row.kind === \'url\'（不是 mime 本身的值 —— 那才是循环论证）')
  // 反面对照：只断「含 —」的话，把 `—` 挪到别的分支也照样绿
  yes(!/^\s*{{\s*row\.mime\s*}}\s*$/m.test(fmtBlock),
     '★★不存在「直接裸渲染 row.mime」的退化写法')

  // 缺陷：忘了 show-overflow-tooltip → 长 mime（如 application/vnd.ms-…）
  //   静默截断成 `application/vnd…`，用户看不出文件到底什么格式。
  //   ⚠️ 这里钉的是「开标签上写了这个属性」，**不**钉它在 slot 下运行时是否生效
  //   —— 那一条在浏览器里验（见文件头的局限声明）。
  yes(/show-overflow-tooltip/.test(openTagOf(LABEL.format)),
     '★「文件格式」列开了 show-overflow-tooltip（长 mime 不静默截断）')
  // 反面：写成 `:show-overflow-tooltip="false"` 之类的反向绑定
  yes(!/:show-overflow-tooltip\s*=\s*"false"/.test(openTagOf(LABEL.format)),
     '★show-overflow-tooltip 没有被反向绑成 false')
}

// ⚠️ 这一组单独成 `console.log` 段而不是并进第 1 组：它盯的是**别的**缺陷
//   （回退到 720 → 新列被挤掉，出现横向滚动条），混在一起会让失败时看不出是哪一条。
console.log('\n== 2) 弹窗加宽到 800px（装得下 7 列的前提） ==')
{
  const dialogTag = /<el-dialog[^>]*>/.exec(pickerTpl)?.[0] ?? ''
  yes(dialogTag !== '', '（前提）能定位 el-dialog 开标签')
  yes(/width="800px"/.test(dialogTag),
     '★弹窗宽 800px（720 装不下 744px 的 7 列 → 会被挤成横向滚动条）')
  // 反面对照：pin 住具体值，否则改成 760px 也照样绿（760 装不下 744 + 边框余量）
  yes(!/width="720px"/.test(pickerTpl),
     '★720px 已经被换掉（没有第二个 el-dialog 偷偷留在 720）')
  eq((pickerTpl.match(/<el-dialog/g) ?? []).length, 1, '（前提）只有一个 el-dialog，宽度的归属无歧义')
}

// ⚠️ 回归钉：加一列时最容易顺手砍别的列（"太宽了，把名称缩一点吧"），
//   而砍掉名称后没人会觉得是 bug —— 名字短一点而已，界面不报错。
console.log('\n== 3) 原有 6 列宽度未被削减（回归钉） ==')
{
  // 每个值都钉**具体数字**：只断「有 width」的话，56 改成 30 也照样绿。
  eq(widthOf(LABEL.icon), 56, '★首列（缩略图/图标）宽仍为 56')
  eq(widthOf(LABEL.name), 160, '★「名称」列仍为 160（唯一吃余量的列，最容易被顺手砍）')
  eq(widthOf(LABEL.id), 136, '★「资源 ID」列仍为 136（10 位 id 的 `asset:<id>` 不截断）')
  eq(widthOf(LABEL.kind), 110, '★「类型」列仍为 110（放 el-tag「本地上传」四个字）')
  eq(widthOf(LABEL.size), 96, '★「大小」列仍为 96')
  eq(widthOf(LABEL.refs), 76, '★「引用」列仍为 76')
  // 「名称」必须是 min-width（唯一弹性列）：写成固定 width 就抢不到余量了
  yes(/min-width="160"/.test(openTagOf(LABEL.name)),
     '★「名称」仍是 min-width（唯一吃余量的列，没被钉成固定宽）')

  // 合计宽度必须放得进 800px 弹窗的内容区（约 768px）。钉**算式**而不是
  // 钉一个魔数：任何人再加一列（>24px）这里立刻红，而不是等到浏览器里看到滚动条。
  const widths = [LABEL.icon, LABEL.name, LABEL.id, LABEL.kind, LABEL.format, LABEL.size, LABEL.refs]
    .map(widthOf)
  const known = widths.filter((w): w is number => w !== null)
  eq(widths.filter((w) => w === null).length, 0, '（前提）7 列的宽度都取得到')
  eq(known.length, 7, '（前提）表格里恰好是 7 列（多一列少一列都要在这里现形）')
  const total = known.reduce((a, b) => a + b, 0)
  yes(total <= 768,
     `★7 列合计 ${total}px ≤ 800px 弹窗内容区 ~768px（超了就出横向滚动条）`)
  // 反向：也不能太宽 —— 离 768 太近的话，弹窗内边距一改就溢出
  yes(total >= 700, `★合计 ${total}px 没缩水到 700px 以下（否则列被压扁了）`)
}

// ⚠️ 需求③。三个子决定各自有代价，都钉住，免得下一个人「顺手优化」回去。
console.log('\n== 4) url 型图标的完整 URL 悬浮提示 ==')
{
  // 首列（label=""）的整段
  const iconCol = blockOf(LABEL.icon)
  yes(iconCol !== '', '（前提）能定位首列的整段源码')

  // 缺陷：长 URL 看不全 —— 用户复制到模板里才发现少了半截，
  //   而「少了半截的 URL」在联调时表现为一个说不清的 404。
  yes(/row\.url/.test(iconCol),
     '★首列的 tooltip 内容是 row.url（不是资源名/不是 mime）')

  // 缺陷：用了原生 `title` → 延迟约 1 秒、系统黄框样式、长 URL 超出屏幕就被截断，
  //   而且移动端根本不触发。需求③ 明确要求只用 el-tooltip。
  yes(/<el-tooltip/.test(iconCol),
     '★url 型用 el-tooltip 悬浮（不是原生 title：延迟 1 秒、系统样式、长 URL 看不全）')
  // 反面对照：只断「有 el-tooltip」的话，把它和原生 title **并存**也照样绿，
  //   而原生 title 会叠在上面（先弹系统的、再弹自己的），用户看到两套。
  yes(!/(:|\s)title=/.test(iconCol),
     '★首列不再有原生 :title / title=（两套提示会同时弹出来）')

  // 缺陷：tooltip 挂在 `el-icon` 上 → `el-icon` 是组件根节点，某些路径下
  //   `pointer-events` 被关掉就收不到 mouseenter，tooltip **静默不弹**且不报错。
  //   包一层 `<span>` 是「能收到鼠标事件」的结构性保证。
  yes(/<span[^>]*>\s*<el-icon/.test(iconCol),
     '★tooltip 的触发元素包在 <span> 里（el-icon 可能 pointer-events:none → 静默不弹）')
  yes(/<el-tooltip[\s\S]*?<span/.test(iconCol),
     '★那个 <span> 确实在 el-tooltip 内部（不是别处一个无关的 span）')

  // 等宽 + 换行：长 URL 必须**能看完**。`word-break: break-all` 是关键 ——
  //   `el-popper` 自带的是 `overflow-wrap: break-word`，它只在有空格处断，
  //   而 URL 通常一个空格都没有 → 结果就是横向溢出、还是看不全。
  // ⚠️ 正则要能吃下 `:global(...)` 包裹：写成 `:global(.el-popper.ap-url-tip) { … }`
  //   时，`.ap-url-tip` 与 `{` 之间隔着 `)`。第一版没吃这层括号，实测直接红 ——
  //   提醒下一个人：**这层 `:global` 是必须的**（popper teleport 到 body，
  //   scoped 选择器够不到它），不是可以随手删掉的装饰。
  const tipStyle = /\.ap-url-tip\)?\s*(?:,[\s\S]*?)?\{\s*([\s\S]*?)\n\}/.exec(pickerStyle)?.[1] ?? ''
  yes(tipStyle !== '', '（前提）能定位 tooltip 的 popper 样式块 .ap-url-tip')
  yes(/monospace/.test(tipStyle), '★popper 用等宽字体（URL 在等宽下才读得出结构）')
  yes(/word-break:\s*break-all/.test(tipStyle),
     '★popper 用 word-break: break-all（el-popper 自带的 break-word 在无空格 URL 上不断）')
  // 限宽：不限宽的话超长 URL 会把 popper 撑到全屏宽
  yes(/max-width:\s*\d+px/.test(tipStyle), '★popper 限了 max-width（超长 URL 不撑满全屏）')
  // 字体栈与 TemplateEditor / MatchCondRow / AssetRefCell 同一份，
  //   免得同一段 URL 在两个界面长得不一样（用户会以为是两样东西）
  yes(/ui-monospace/.test(tipStyle) && /SFMono-Regular/.test(tipStyle)
     && /Menlo/.test(tipStyle) && /Consolas/.test(tipStyle),
     '★字体栈与 TemplateEditor / MatchCondRow 同一份（同一段 URL 在两处长得一样）')

  // 缺陷：样式写在 scoped 里（去掉 `:global`）→ popper 被 teleport 到 body 下，
  //   scoped 的 data 属性选择器够不到它。这条**不报错**，只是限宽与换行全部失效，
  //   长 URL 静默变回一条看不全的黑条 —— 本组其余几条照样绿（它们只认
  //   「样式块里有这些属性」，不认「这个选择器命中不命中」）。所以单独钉它。
  yes(/:global\([^)]*\.ap-url-tip[^)]*\)/.test(pickerStyle),
     '★★popper 样式带 :global（去掉它 → 限宽/换行静默失效，popper 挂在 body 下）')

  // ⚠️ 需求③ 明确「只做悬浮，故意不做成链接」。picker 里点击整行 = 选中资源
  //   并插入引用；要加链接目标就得 @click.stop 挡误触，多一个出错面
  //   （漏了 stop → 点图标变成选中；stop 位置写错 → 图标点不动）。这里钉死它。
  yes(!/@click/.test(iconCol),
     '★★图标上没有 @click（只悬浮不做链接：点整行仍=选中并插入引用）')
  yes(!/<a[\s>]/.test(iconCol),
     '★★图标没有退化成 <a>（picker 里不需要链接目标）')

  // ⚠️ tooltip 必须**只**挂在 url 型分支上。挂到 `v-else`（本地上传的
  //   Document 图标）上会给没有 url 的行弹一个空提示 —— 而 upload 行的
  //   `row.url` 是 null，弹出来是空白框，看着像坏了。
  // ⚠️ 起点必须是 `<el-tooltip` **本身**：从 `v-else-if` 起切会把开标签
  //   （连同它的 `v-else-if` 属性）留在片段之外，那条「tooltip 在 url 分支上」
  //   就永远判不到它要判的东西 —— 第一版就这么写错了（实测红）。
  const urlBranch = /<el-tooltip[^>]*v-else-if="row\.kind === 'url'"[\s\S]*?(?=<el-icon v-else>)/.exec(iconCol)?.[0] ?? ''
  yes(urlBranch !== '', '（前提）能切出 url 型那一段（<el-tooltip … 到 v-else 之前）')
  yes(/<el-tooltip/.test(urlBranch), '★tooltip 挂在 url 型分支上')
  // 反面对照：只断「url 分支里有 tooltip」的话，再给 Document 图标也包一个照样绿。
  //   ⚠️ 必须加 `urlBranch !== ''` 守卫：`indexOf('')` 恒为 0，取到的会是**整列**，
  //   而整列当然含 el-tooltip → 这条在「tooltip 压根没建」时也是绿的（恒真）。
  const nonUrlBranch = urlBranch === ''
    ? '' : iconCol.slice(iconCol.indexOf(urlBranch) + urlBranch.length)
  yes(urlBranch !== '' && !/<el-tooltip/.test(nonUrlBranch),
     '★★非 url 型（Document 图标）不挂 tooltip（否则给 null 的 url 弹空框）')
  // 反面对照：不能把 v-else-if 改成 v-if（那会让有缩略图的 upload 行也弹 URL）
  yes(/v-else-if="row\.kind === 'url'"/.test(iconCol),
     '★★url 分支仍是 v-else-if（改成 v-if 会让 upload 行也弹 URL）')
}

// 文件末尾两条自校验：防止「改了断言忘了改文件头的清单」这个小数点漂移
// （`asset-library.test.mts` 自己的头部已经漂过四次，见那里的注释）。
{
  const self = readFileSync(new URL(import.meta.url), 'utf8')
  const declared = /断言清单（(\d+)\s*组\s*\/\s*(\d+)\s*条）/.exec(self)
  const SELF_CHECK_COUNT = 2
  yes(
    declared !== null && Number(declared[2]) === pass + fails + SELF_CHECK_COUNT,
    `★文件头声明 ${declared?.[2] ?? '?'} 条 = 实测 ${pass + fails} + 本组 ${SELF_CHECK_COUNT} 条`
    + '（防止清单漂移；改断言忘了改清单会红）',
  )
  const actualGroups = (self.match(/^console\.log\('\\n== /gm) || []).length
  yes(
    declared !== null && Number(declared[1]) === actualGroups,
    `★文件头声明 ${declared?.[1] ?? '?'} 组 = 实测 ${actualGroups} 个 == 段`,
  )
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log(`${pass + fails} 条断言全部通过`)
