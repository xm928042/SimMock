/**
 * 用户手册 markdown 的**渲染形状**断言（docs/user-manual.md）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/user-manual-markdown.test.mts
 * 预期末行「全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * 为什么需要它：手册是**用户点开就看的文本**，也是 AI 卡片的副本（后端
 * ai_knowledge._entries() 读同一份），但它既不在 .vue 模板里、也不在后端代码里 ——
 * 三期验收的静态扫描器（编译 .vue + 源码补扫）**结构上看不见 .md**，于是
 * 「字面 `**`」这类缺陷一路全绿到用户面前。要下「用户看不到星号」的结论，只能用
 * **产品同一个渲染器**（marked，ManualDrawer 用的那个）把 .md 渲出来看。
 *
 * 机制（marked 18.0.5 实测）：CommonMark 的 flanking 规则。`**「应用」**写入…`
 * 这种写法里，开定界符**前是汉字、后是 CJK 标点** → 不算 left-flanking；闭定界符
 * **前是 `」`、后是汉字** → 不算 right-flanking。整对强调不成立 → 星号裸显，
 * 而且 `<strong>` 会**落到别的词上**（跨对配对）：
 *   `外加两个按钮——**「应用」**写入变量行、**「用整值」**放弃…`
 *   → `外加两个按钮——**「应用」<strong>写入变量行、</strong>「用整值」**放弃…`
 * 修法是把引号挪到强调外面（`「**应用**」`）：强调内容以汉字起止、两侧贴着标点，
 * flanking 恒成立，且强调范围与「按钮名」这个原意一致。
 *
 * ⚠️ 渲染器配置：这里用裸 `marked.parse`，与 ManualDrawer 的差异只有 heading
 * 渲染器（加 id 供目录跳转）。**flanking 判定发生在 inline lexer 里，早于
 * renderer**，故本文件的结果与产品一致 —— 这一点是它敢当守卫的前提。
 *
 * ============================ 断言清单（6 组 / 25 条）============================
 *   1) 整篇渲染后，代码块外零字面 `**`（2）
 *   2) 四处修复点的强调**落点**（正向对照：防「删掉强调让断言通过」）（6）
 *   3) 自证：真的读到了手册（长度 / 标题数 / <strong> 数下限）（3）
 *   4) 变异对照：修复前的写法喂给同一渲染器，必须复现出字面 `**`（2）
 *   5) 标题层级不跳级（代码块内的 # 不算标题）（2）
 *   6) 手册表格的横向滚动容器（ManualDrawer 源码判据 + 自证）（10）
 * 条数改了同步改这一行，以及 scripts/README.md 的计数表。
 * ===============================================================================
 */
import { readFileSync } from 'node:fs'

import { marked } from 'marked'

let fails = 0
let checks = 0
function ok(label: string) { checks++; console.log(`✓ ${label}`) }
function bad(label: string, detail = '') { checks++; fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) bad(label, `实际 ${a}\n    期望 ${e}`)
  else ok(label)
}
/** 渲染后的正文（代码块内的 `***` 是脱敏示例，不算缺陷，故先摘掉 code span） */
function renderProse(md: string): string {
  return marked.parse(md).replace(/<code>[\s\S]*?<\/code>/g, '')
}
function literalAsterisks(html: string): number {
  return (html.match(/\*\*/g) || []).length
}

const manualPath = new URL('../../docs/user-manual.md', import.meta.url)
const manualEnPath = new URL('../../docs/user-manual.en.md', import.meta.url)
const src = readFileSync(manualPath, 'utf8')
const enSrc = readFileSync(manualEnPath, 'utf8')
const prose = renderProse(src)

// ---- 1) 整篇：代码块外零字面 `**` ----
console.log('\n== 1) 整篇渲染：代码块外零字面 `**`')
eq(literalAsterisks(prose), 0, '整篇渲染后代码块外没有字面 `**`（有的话用户直接看到星号）')
// 自证的一半：这个数**不是**因为整篇渲染失败而恒为 0
eq(prose.includes('<p>'), true, '渲染确实产出了正文（不是空串/错误页）')

// ---- 2) 四处修复点的强调落点（正向对照）----
// 只断言「没有星号」是不够的：把 `**…**` 整对删掉同样能过。这里钉住**强调落在哪个词上**。
console.log('\n== 2) 四处修复点：强调落在该落的词上')
for (const frag of [
  '外加两个按钮——「<strong>应用</strong>」写入变量行、「<strong>用整值</strong>」放弃正则按整值回填',
  '推导结果照样标「<strong>猜的</strong>」，因为机器猜不出',
  '所以「应用」<strong>一开始是关着的，必须先点「测试」</strong>：测试在<strong>同一段</strong>文字上跑一遍，',
  '界面会提示「<strong>图已变更（这是当前版本）</strong>」——它不会假装你看到的就是历史快照。',
]) {
  if (prose.includes(frag)) ok(`强调落点正确：${frag.slice(0, 34)}…`)
  else bad(`强调落点不对：${frag.slice(0, 34)}…`, '（星号没了但强调没了/落错词，与裸显同样算缺陷）')
}
eq(prose.includes('<strong>应用</strong>'), true, '「应用」按钮名是粗体（不是靠删掉强调换来的零星号）')
eq(prose.includes('<strong>用整值</strong>'), true, '「用整值」按钮名是粗体')

// ---- 3) 自证：真的读到了手册 ----
console.log('\n== 3) 自证：读到的是真手册')
eq(src.length > 50000, true, `手册源码非空且够长（实测 ${src.length} 字符）`)
const strongs = (prose.match(/<strong>/g) || []).length
eq(strongs >= 500, true, `强调总数不低于 500（实测 ${strongs}）—— 防「整篇强调被删光」也算过`)
eq((marked.parse(src).match(/<h[23]>/g) || []).length >= 20, true, '至少 20 个 h2/h3 小节（防读到别的文件）')

// ---- 4) 变异对照：这个守卫真的抓得住这类缺陷 ----
// 把修复**前**的原句喂给同一个渲染器。必须复现出字面 `**` —— 否则说明本文件
// 用的渲染路径与产品不一致（那样第 1 组就是恒真的），这一组是整组的可信度来源。
console.log('\n== 4) 变异对照：修复前的写法必须复现出字面 `**`')
const broken = renderProse('外加两个按钮——**「应用」**写入变量行、**「用整值」**放弃正则按整值回填')
eq(literalAsterisks(broken), 2, '修复前的写法渲染出 2 个字面 `**`（守卫的敏感度自证）')
eq(broken.includes('<strong>写入变量行、</strong>'), true,
   '且 `<strong>` 落在**错的词**上（裸显只是表征，落错词才是真危害）')

/* ---- 5) 标题层级不跳级（2026-10-29 typeset 审计补）----
 *
 * 实测修前：docs/user-manual.md 第 510 行是 `####`（H4），而它的上级是
 * `## 6. 响应头`（H2）—— 中间缺一个 H3。两份手册同样位置同样错。
 * 危害：手册左侧目录按标题层级缩进，跳级会让这一节缩得比同级深一级，
 * 读者以为它从属于 6.1/6.2，实际它是 `## 6` 的导语。
 * 修法：降成加粗引导句（`**…**`），语义是导语不是子节，同节内已有
 * 先例（`**Stub 优先级更高**`）。**不能**降成无编号 H3 —— 实测所有 H2
 * 下的第一个 H3 都带编号，无编号 H3 打头会破坏体例；也**不能**给它编号
 * 6.1 再顺延 —— 那会改 slug，而别名表的键就是中文标题 slug
 * （`'61-content-type-自动派发'`），一改就全悬空。
 *
 * 为什么必须跳过代码块：手册的 bash 示例里有 `# 项目配置示例（…）`，
 * 按行首 `#` 数标题会把它误报成第二个 H1（我第一遍就这么数错）。 */
console.log('\n== 5) 标题层级不跳级（代码块内的 # 不算标题）')
for (const [name, text] of [['zh', src], ['en', enSrc]] as const) {
  let inFence = false
  let prev = 0
  const jumps: string[] = []
  text.split('\n').forEach((line, i) => {
    if (/^\s*```/.test(line)) { inFence = !inFence; return }
    if (inFence) return
    const m = /^(#+)\s+/.exec(line)
    if (!m) return
    const depth = m[1].length
    if (prev > 0 && depth > prev + 1) jumps.push(`第 ${i + 1} 行 h${prev} → h${depth}`)
    prev = depth
  })
  eq(jumps.length, 0, `${name} 手册无跳级标题（${jumps.length} 处）${jumps.length ? '：' + jumps.slice(0, 5).join('; ') : ''}`)
}

/* ---------------------------------------------------------------------------
 * 6) 手册表格的横向滚动容器（ManualDrawer）
 *
 * 英文手册的 Faker 表宽 640px，`.manual-body` 在 1024/768 只有 411/506px，
 * 父级 `overflow-x: hidden` —— 右侧列**消失且无法滚动**。中文表窄，之前四档
 * 实测全 0，所以这个缺陷只在英文界面暴露。
 *
 * 为什么是读源码而不是渲一遍：包裹发生在组件的 `rendered` computed 里，
 * 不在本文件的渲染管线上。为它抄一份实现 = 手写第二份词法器（缺陷之源）。
 * 这里钉两件事：① marked 确实输出字面 `<table>`（包裹判据的前提成立）；
 * ② 组件里两处 replaceAll 与 CSS 都在。①若失效会先红，不会静默假绿。
 * ------------------------------------------------------------------------ */
console.log('\n== 6) 手册表格：横向滚动容器')
{
  const tableHtml = marked.parse('| a | b |\n| --- | --- |\n| 1 | 2 |\n')
  eq(tableHtml.includes('<table>'), true, '6.1 前提：marked 输出字面 `<table>`（replaceAll 能命中）')

  const drawer = readFileSync(
    new URL('../src/components/workbench/ManualDrawer.vue', import.meta.url), 'utf8')
  // 行首注释 + **行内块注释**都要剥（审计 E4b：`/* overflow-x: auto */` 写在
  // 另一个属性的行尾，能伪造出「有 auto」的假绿）。
  const codeOnly = drawer
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .filter((l) => !/^\s*(\/\/|\*)/.test(l))
    .join('\n')
  eq(codeOnly.includes(`replaceAll('<table>', '<div class="table-scroll"><table>')`), true,
    '6.2 ★开标签被包进 .table-scroll')
  eq(codeOnly.includes(`replaceAll('</table>', '</table></div>')`), true,
    '6.3 ★闭标签同步包裹')
  // ⚠️ 只看**第一个**匹配块是假绿（审计 E1/E3）：后面同名块或 @media 里
  // 覆盖成 `overflow-x: hidden` 时层叠后者胜，768 宽实际被裁，而守卫仍绿。
  // 所以收集**所有**块，逐块看有没有把横向滚动关掉。
  const blocks = [...codeOnly.matchAll(/\.table-scroll\)\s*\{([^}]*)\}/g)].map((m) => m[1])
  eq(blocks.length > 0, true, '6.4 .table-scroll 有样式块')
  const shut = blocks.filter((b) => /overflow-x\s*:\s*(hidden|clip|visible)/.test(b))
  eq(shut.length, 0, `6.5 ★没有任何 .table-scroll 块关掉横向滚动（${shut.length} 块）`)
  eq(blocks.some((b) => /overflow-x\s*:\s*auto/.test(b)), true,
    '6.6 ★至少一个块可横向滚动（父级是 hidden，只有这里能滚）')
  eq(blocks.some((b) => /max-width\s*:\s*100%/.test(b)), true, '6.7 容器不撑破抽屉')
  // 自证：注释里的同一行不许满足 6.2
  eq(codeOnly.replace(/\n/g, ' ').includes("replaceAll('<table>', '<div class=\"table-scroll\"><table>')"),
    true, '6.8 判据自证：正例仍命中（上一条的剥注释没把代码也删掉）')
  const commented = '// replaceAll(\'<table>\', \'<div class="table-scroll"><table>\')'
    .split('\n').filter((l) => !/^\s*(\/\/|\/\*|\*)/.test(l)).join('\n')
  eq(commented.includes('table-scroll'), false, '6.9 判据自证：注释里的写法不算数')
  // 6.10：行内块注释不许伪造 auto
  const inline = 'x { overscroll-behavior-x: contain; /* overflow-x: auto */ }'
    .replace(/\/\*[\s\S]*?\*\//g, '')
  eq(/overflow-x\s*:\s*auto/.test(inline), false, '6.10 判据自证：行内注释里的 auto 不算数')
}

if (fails) { console.error(`\nuser-manual-markdown：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（user-manual-markdown：${checks} 条断言）`)
