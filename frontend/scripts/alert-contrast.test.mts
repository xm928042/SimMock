/**
 * el-alert 皮肤守卫（2026-10-28 首轮；2026-11-07 二轮：紧凑化）
 *
 * 首轮：全站 30 处 el-alert 从未被覆盖文字色，EP 出厂默认四色在浅底上全部
 * 低于 WCAG AA 的 4.5:1（error 2.61 / warning 2.04 / success 2.08 / info 2.53）。
 *
 * 二轮：用户实报「红色提示不符合系统，且好大」—— 实测 .sl-no-default 为
 * 248×86，28px 实心图标、13px 标题 + 12px 操作行、EP 出厂粉底 #fef0f0；
 * 同一块里还有三种红（标题 #b91c1c / 图标 #b3352f / 按钮 #dc2626）。
 * 修法：全局 .el-alert 收进系统 hint 档（12px 字 / 16px 图标 / 8px 12px
 * 内距 / soft token 底），文字与图标共用一个语义色；深色换 chip 档提亮值。
 *
 * 本文件钉：
 *   ① 四种 type 的底色/文字色 token，且深色有对应 chip 档；
 *   ② 紧凑尺寸（通过 EP 的 --el-alert-* 变量，不是逐后代硬改）；
 *   ③ 标题选择器带 .with-description（EP 对「有 default 插槽」的 alert 用
 *      (0,2,0) 特异度，只写单类会被静默压住 —— 实测踩过）；
 *   ④ 不许有人改回 --el-color-error/warning/success/info（会溢出到按钮/tag）；
 *   ⑤ 不许再有组件在 scoped 样式里给 el-alert 内部节点写颜色（第二份实现必然漂移）。
 */
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse as parseSfc } from 'vue/compiler-sfc'
import { classOf, collectElements, bindExpr, directiveOf, normExpr } from './guard-sfc.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
/* WCAG 相对亮度与对比度（与 chip-contrast.test.mts 同一套算法，勿各写一份口径） */
function luminance(hex: string): number {
  const h = hex.replace('#', '')
  const channels = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255)
  const lin = channels.map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
}
function contrast(a: string, b: string): number {
  const la = luminance(a)
  const lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}
/* 从主题文件里读真实 token 值：只查 `var(--token)` 而不查 token 本身，
   把 token 改暗（如 warning #805500 → #f5d90a）守卫仍会绿，注释里的对比度
   就成了没有约束的说明文字。 */
function hexOf(src: string, name: string): string {
  return new RegExp(`${name}:\\s*(#[0-9a-fA-F]{6});`).exec(src)?.[1] ?? ''
}
function rgbaOf(src: string, name: string): [number, number, number, number] | null {
  const m = new RegExp(`${name}:\\s*rgba\\(\\s*(\\d+),\\s*(\\d+),\\s*(\\d+),\\s*([\\d.]+)\\s*\\);`).exec(src)
  return m ? [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])] : null
}
function blendOver(rgba: [number, number, number, number], bgHex: string): string {
  const h = bgHex.replace('#', '')
  const bg = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16))
  const out = [0, 1, 2].map((i) => Math.round(rgba[i] * rgba[3] + bg[i] * (1 - rgba[3])))
  return `#${out.map((v) => v.toString(16).padStart(2, '0')).join('')}`
}

function eq(actual: unknown, expected: unknown, label: string) {
  if (actual === expected) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); console.error(`  期望 "${expected}"，实得 "${actual}"`); fails++ }
}

const read = (rel: string): string =>
  readFileSync(fileURLToPath(new URL(`../${rel}`, import.meta.url)), 'utf8')

const theme = read('src/styles/theme.css')
const dark = read('src/styles/dark.css')

/* ⚠️ 判 CSS「有没有出现某个声明」必须用 codeOnly（剥掉注释），不能用 theme：
   theme.css 的注释里大量引用变量名与字面量来说明"我们**没有**改什么"
   （如「不写成 .el-alert .el-button--small」「若想加 --el-color-error: …」），
   不剥就会命中自己的注释 —— 2026-10-28 实测：只在注释里写一句带
   `--el-color-error: #dc2626;` 的说明，两条"未定义"断言立刻假红，代码完全无辜。
   同族问题在组 7 表现为假红，在别处表现为假绿，见文件头注释。 */
const codeOnly = theme.replace(/\/\*[\s\S]*?\*\//g, '')
const darkOnly = dark.replace(/\/\*[\s\S]*?\*\//g, '')

console.log('\n== 1) 四种 type：soft 底 + 系统语义文字色（浅色）==')
{
  /* 2026-11-07 二轮改为 --mp-color-* 系列（不再用 chip 档），实测对比度：
     danger 4.98 / warning 5.69 / success 5.47 / info 5.24，全部 ≥ AA 4.5:1。
     换任何一个都要重算。 */
  const expect: [string, string][] = [
    ['error', 'danger'],
    ['warning', 'warning'],
    ['success', 'success'],
    ['info', 'primary'],
  ]
  for (const [type, token] of expect) {
    const re = new RegExp(
      `\\.el-alert--${type}\\.is-light\\s*\\{[^}]*background:\\s*var\\(--mp-color-${token}-soft\\)`
    )
    yes(re.test(codeOnly), `.el-alert--${type}.is-light 底色用 var(--mp-color-${token}-soft)`)
    const reColor = new RegExp(
      `\\.el-alert--${type}\\.is-light\\s*\\{[^}]*color:\\s*var\\(--mp-color-${token}\\)`
    )
    yes(reColor.test(codeOnly), `.el-alert--${type}.is-light 文字色用 var(--mp-color-${token})`)
    /* description/icon 统一 inherit：一个 alert 内只出现一个语义色。
       不仅要出现选择器，还必须真的写 color: inherit —— 否则将来的
       `color: #xxx` 也能喂饱这条断言。 */
    const inheritBlock = new RegExp(
      `\\.el-alert--${type}\\.is-light \\.el-alert__description[\\s\\S]*?\\{([^}]*)\\}`
    ).exec(codeOnly)?.[1] ?? ''
    yes(/color:\s*inherit/.test(inheritBlock),
      `.el-alert--${type}.is-light 的 description 明确 color: inherit`)
    yes(new RegExp(
      `\\.el-alert--${type}\\.is-light \\.el-alert__icon`
    ).test(codeOnly), `.el-alert--${type}.is-light 的 icon 有继承规则`)
    /* 同一 type 只允许一个颜色来源：后面再补一条固定色规则会静默赢，
       而上面的 inherit 断言只看到第一条。 */
    const descCount = (codeOnly.match(
      new RegExp(`\\.el-alert--${type}\\.is-light \\.el-alert__description`, 'g')
    ) ?? []).length
    yes(descCount === 1, `${type} description 只有一个颜色来源（实得 ${descCount}）`)
  }
  /* 深色不是第二套形状，只换四个容器色（chip 档提亮值）。 */
  for (const [type, token] of [
    ['error', '--mp-chip-delete'],
    ['warning', '--mp-chip-template'],
    ['success', '--mp-chip-get'],
    ['info', '--mp-on-soft-info'],
  ] as const) {
    /* 必须检查**所有**同名深色块，且不能只认 `.is-light`：追加一条裸
       `.el-alert--info { background: … }` 或同选择器的新规则都会成为第二份背景
       并静默赢，只取第一条匹配时漏判。 */
    const blocks = [...darkOnly.matchAll(new RegExp(
      `:root\\[data-theme="dark"\\] \\.el-alert--${type}(?:\\.is-light)?\\s*\\{([^}]*)\\}`, 'g'
    ))].map((m) => m[1] ?? '')
    yes(new RegExp(
      `:root\\[data-theme="dark"\\] \\.el-alert--${type}\\.is-light\\s*\\{[^}]*color:\\s*var\\(${token}\\)`
    ).test(darkOnly), `深色 .el-alert--${type} 用 var(${token})`)
    /* 深色底色必须继续由浅色规则的 soft token 给（dark.css 只换文字色）。
       若有人在深色块里补一条 background（例如误把 chip 文字色当底色），
       文字与底同色 = 1:1，但只查 color 的断言照样绿。这里直接禁止第二份背景。 */
    yes(blocks.length > 0 && blocks.every((b) => !/background(?:-color)?\s*:/.test(b)),
      `★深色 .el-alert--${type} 不另写背景（soft token 单源）`)
  }
  /* 深色对比度是按这四个 chip 值算的（5.43 / 6.50 / 6.50 / 7.51）。
     只查 `var(--token)` 不查 token 值，把 token 改暗仍会绿；这里把值也钉住，
     改值时必须重算并同步注释。 */
  for (const [token, value] of [
    ['--mp-chip-delete', '#ff7b72'],
    ['--mp-chip-template', '#e3b341'],
    ['--mp-chip-get', '#56d364'],
    ['--mp-on-soft-info', '#a8c6e6'],
  ] as const) {
    yes(new RegExp(`${token}:\\s*${value};`).test(darkOnly),
      `★深色 ${token} = ${value}（alert 对比度按这组值算，改值必须重算）`)
  }
  /* 反向：原先深色把标题/描述一律改中性色，红色提示只剩图标是红的。 */
  yes(!/:root\[data-theme="dark"\] \.el-alert__title/.test(darkOnly),
    '★反向：深色没有把 alert 标题改回中性文字色')
}

console.log('\n== 1b) 语义 token 实测对比度（改值必须重算）==')
{
  /* 只断言“用了哪个 var”不够：token 自己的值被改暗时，注释里的
     “4.98 / 5.69 / 5.47 / 5.24” 会静默失真。这里直接读 token 值计算。 */
  const lightPairs = [
    ['error', '--mp-color-danger', '--mp-color-danger-soft'],
    ['warning', '--mp-color-warning', '--mp-color-warning-soft'],
    ['success', '--mp-color-success', '--mp-color-success-soft'],
    ['info', '--mp-color-primary', '--mp-color-primary-soft'],
  ] as const
  for (const [type, fgName, bgName] of lightPairs) {
    const fg = hexOf(theme, fgName)
    const bg = hexOf(theme, bgName)
    const ratio = fg && bg ? contrast(fg, bg) : 0
    yes(ratio >= 4.5,
      `浅色 ${type} ${fg || '?'} / ${bg || '?'} = ${ratio.toFixed(2)}:1（≥4.5）`)
  }
  /* 深色 soft 是 rgba，叠在卡片底上才是实际背景；卡片底也从 token 读。 */
  const card = hexOf(dark, '--mp-color-bg-card')
  const darkPairs = [
    ['error', '--mp-chip-delete', '--mp-color-danger-soft'],
    ['warning', '--mp-chip-template', '--mp-color-warning-soft'],
    ['success', '--mp-chip-get', '--mp-color-success-soft'],
    ['info', '--mp-on-soft-info', '--mp-color-primary-soft'],
  ] as const
  for (const [type, fgName, softName] of darkPairs) {
    const fg = hexOf(dark, fgName)
    const soft = rgbaOf(dark, softName)
    const bg = soft && card ? blendOver(soft, card) : ''
    const ratio = fg && bg ? contrast(fg, bg) : 0
    yes(ratio >= 4.5,
      `深色 ${type} ${fg || '?'} / ${bg || '?'}（soft 叠在 ${card || '?'} 上）= ${ratio.toFixed(2)}:1（≥4.5）`)
  }
}

console.log('\n== 2) 紧凑尺寸：12px 字 / 16px 图标 / 8px 12px 内距 ==')
{
  const root = /\.el-alert\s*\{([^}]*)\}/.exec(codeOnly)?.[1] ?? ''
  yes(/--el-alert-padding:\s*8px 12px/.test(root), '内距 8px 12px（原 EP 8px 16px + 主题 10px 14px）')
  yes(/--el-alert-title-font-size:\s*12px/.test(root), '单标题字号 12px')
  yes(/--el-alert-title-with-description-font-size:\s*12px/.test(root),
    '★有描述时的标题字号 12px（EP 出厂 16px，是「好大」的主因）')
  yes(/--el-alert-description-font-size:\s*12px/.test(root), '描述字号 12px')
  yes(/--el-alert-icon-size:\s*16px/.test(root), '普通图标 16px')
  yes(/--el-alert-icon-large-size:\s*16px/.test(root),
    '★大图标 16px（EP 出厂 28px 实心圆，是截图里最刺眼的一处）')
  yes(/align-items:\s*flex-start/.test(root), '多行时顶部对齐（图标跟着首行，不悬在中间）')
  yes(/\.el-alert \.el-alert__icon\.is-big\s*\{[^}]*margin-right:\s*8px/.test(codeOnly),
    '大图标右间距收成 8px（EP 写死 12px）')
  /* 富内容（default 插槽）原先继承 body 的 16px：ProjectSettings 的创建者行、
     新建令牌的 <code> 都会比 12px 标题大一级。标题/描述有自己的字号，这条只管插槽。 */
  yes(/\.el-alert \.el-alert__content\s*\{[^}]*font-size:\s*12px/.test(codeOnly),
    '★默认插槽内容字号 12px（原先继承 body 16px，富内容 alert 比标题大一级）')

  /* ⚠️ 特异度陷阱：EP 对「有 default 插槽」的 alert 用
     `.el-alert__title.with-description`（(0,2,0)），只写 `.el-alert__title`
     （(0,1,0)）会被压住，字号静默保持 16px。实测踩过。 */
  const re = /\.el-alert__title,\s*\n\s*\.el-alert__title\.with-description\s*\{[^}]*font-size:\s*12px/s
  yes(re.test(codeOnly), '标题规则同时含 .el-alert__title 与 .with-description，字号 12px')

  /* 反向：不许改回 EP 的大图标/大标题档。 */
  yes(!/--el-alert-icon-large-size:\s*28px/.test(codeOnly),
    '★反向：大图标没有改回 EP 出厂 28px')
  yes(!/--el-alert-title-with-description-font-size:\s*16px/.test(codeOnly),
    '★反向：有描述标题没有改回 EP 出厂 16px')
}

console.log('\n== 3) 不许改回 EP 语义色变量（会溢出到按钮/tag）==')
{
  /* --el-color-error/warning/success/info 被 62–67 个 EP 组件引用。
     改它们 = 把全站 42 个 danger 按钮、46 个语义色 tag 一起染色，
     远超「提示样式」范围。这里钉住 theme.css 不得定义这四个变量。 */
  for (const v of ['error', 'warning', 'success', 'info']) {
    /* 用 codeOnly 不用 theme：注释里引用变量名极常见，不剥会假红 */
    yes(!new RegExp(`--el-color-${v}\\s*:`).test(codeOnly),
       `theme.css 没有定义 --el-color-${v}（保持 EP 出厂值）`)
  }
}

console.log('\n== 4) 卡片形态与系统一致（8px 圆角 + 1px 淡边）==')
{
  yes(/\.el-alert\s*\{[^}]*border-radius:\s*var\(--mp-radius-md\)/.test(theme),
     '.el-alert 用 --mp-radius-md（8px，卡片级）')
  yes(/\.el-alert\s*\{[^}]*border:\s*1px solid var\(--mp-color-border-light\)/.test(theme),
     '.el-alert 有 1px 淡边（无框浅底会糊在白页面上）')
}

console.log('\n== 5) ElMessage（239 处命令式调用）同一套口径 ==')
{
  /* ElMessage 与 el-alert 同一个病、同一个解法，但它 teleport 到 body，
     scoped 够不到，所以也只能在 theme.css 里治。 */
  for (const [type, token] of [['error', '--mp-chip-delete'],
                               ['warning', '--mp-chip-template'],
                               ['success', '--mp-chip-get'],
                               ['info', '--mp-on-soft-info']] as [string, string][]) {
    /* ⚠️ 必须改 --el-message-text-color 这个中间变量：EP 的文字色规则是
       `.el-message--<type> .el-message__content{color:var(--el-message-text-color)}`，
       颜色由 content 节点自己从变量取，外层直接写 color 会被它盖掉。
       实测踩过：外层写 color 时字号/圆角/投影/图标全生效，唯独文字色
       仍是 EP 的 #67c23a（2.08:1）。 */
    const re = new RegExp(
      `\\.el-message--${type}\\s*\\{[^}]*--el-message-text-color:\\s*var\\(${token}\\)`
    )
    yes(re.test(theme), `.el-message--${type} 用 --el-message-text-color: var(${token})`)
  }
  /* Depth：toast 必须有投影，否则浮在白页面上却和页面同层 */
  yes(/\.el-message\s*\{[^}]*box-shadow:\s*var\(--mp-shadow-md\)/.test(theme),
     '.el-message 有投影（--mp-shadow-md）')
  yes(/\.el-message__content\s*\{[^}]*font-size:\s*13px/.test(theme),
     '.el-message__content 字号 13px（与系统正文同级）')
  yes(/\.el-message\s*\{[^}]*border-radius:\s*var\(--mp-radius-md\)/.test(theme),
     '.el-message 用 --mp-radius-md（8px）')
}

console.log('\n== 6) danger 语义色（20 按钮 + 9 tag，用户批准一并修）==')
{
  /* EP 出厂 #f56c6c：白字配这个底只有 2.90:1，plain/text/link 也只有 2.61–2.90:1。
     改成 #dc2626（白字 4.83:1）。danger 与 error 是 EP 里两个独立变量（值恰好
     相同），所以这里不碰 error 语义的组件。 */
  yes(/--el-color-danger:\s*#dc2626/.test(theme), '--el-color-danger 改为 #dc2626（白字 4.83:1）')
  /* ⚠️ light-3/5/8/9 必须一起改：EP 的这些档位是写死的常量，不随 base 变。
     只改 base 的话，hover 仍落到浅红 #f89898 上，白字 3.01:1 —— 比改之前更差；
     is-plain 的边框/底色也会停在旧色系，与新 base 不协调。
     实测踩过：第一版只改 base，hover 与 plain 两态仍 FAIL。 */
  const shades: [string, string, string][] = [
    ['light-3', '#cc3b3b', 'hover 底（白字 4.93:1）'],
    ['light-5', '#f0a3a3', '描边档（非文字，3:1 即可）'],
    ['light-8', '#fbe4e4', '浅底'],
    ['light-9', '#fffaf9', 'plain 底（#dc2626 字 4.67:1）'],
    ['dark-2',  '#b91c1c', 'active 底（白字 6.47:1）'],
  ]
  /* ⚠️ 不能全文件搜：上一节注释里为了说明 EP 的出厂值，也写了
     `--el-color-danger-light-9:#fef0f0` 这个字符串，全文件搜会命中注释而不是
     真定义（第一版就这么假绿了）。也不能用 /:root\{([\s\S]*?)\n\}/ 切块 ——
     theme.css 有多个 :root 且内部嵌套，那个正则一条都切不出来（第二版踩的）。
     做法：从 `--el-color-danger:` 这条**定义行**出发，向后取 8 行，
     这个范围里只可能有同一组派生档。 */
  const anchor = /\n  --el-color-danger:/.exec(theme)
  yes(!!anchor, '找到 --el-color-danger 定义行（下面几条才有意义）')
  const block = anchor ? theme.slice(anchor.index, anchor.index + 700) : ''
  for (const [shade, want, why] of shades) {
    const got = new RegExp(`--el-color-danger-${shade}:\\s*([^;]+);`).exec(block)?.[1]?.trim()
    yes(got === want, `--el-color-danger-${shade} = ${want}（${why}）`)
  }
}

/* ========= 7) 提示里的操作按钮：宽选择器 + 4 处使用者枚举 ========= */
{
  /* 2026-10-28：这一组先踩了一个大坑，记录在此防止再犯。
     我原来把规则收窄成 `.el-alert.sl-no-default .el-button--small`，理由是
     "全站只有 ApiDetailView 一个 alert 内嵌 small 按钮（扫了 9 条路由）"。
     **这个前提是错的** —— 条件渲染让静态路由扫不到：
       · TryRunner.vue:161        v-if="projectId"
       · ProjectSettingsView.vue:49   访客身份才渲染
       · ProjectSettingsView.vue:526  新建令牌后才有 newTokenRaw
     收窄把这 3 处从 12px 打到 12.5px（主题 .el-button--small 是 12.5px，
     EP 出厂是 12px，宽规则特异度 (0,2,0) 压住了主题档）。
     穷举全仓 <el-alert> 块后确认**当时共 4 处**。已退回宽选择器。
     2026-11-08：ApiDetailView 的"无默认兜底"红条随产品规则移除（无默认时由
     最小 id 的模板接替），使用者降为 3 处；块扫描仍同时认 el-alert 与
     InlineErrorHint（ExampleEditor 的预览错误走后者）。
     教训：**不要用动态覆盖（扫页面）反推静态全集**，要 AST/grep 穷举。 */

  /* ① 规则本体存在，且是宽选择器 */
  const m = /\.el-alert \.el-button--small\s*\{([^}]*)\}/.exec(codeOnly)
  yes(!!m, 'theme.css 里有 .el-alert .el-button--small 规则（剥注释后）')
  const body = m?.[1] ?? ''
  eq(/font-size:\s*([\d.]+)px/.exec(body)?.[1], '12',
     '该规则 font-size 是 12px（4 处 alert 按钮统一档）')

  /* ② 反向：不许再收窄成任何带限定类的写法。
     ⚠️ 剥注释后查：theme.css 注释里就写着"不要收窄"这句说明，不剥会假红。 */
  yes(!/\.el-alert\.[\w-]+ \.el-button--small/.test(codeOnly),
     '选择器没有收窄成 .el-alert.<限定类> .el-button--small（2026-10-28 的回归修法）')

  /* ③ 枚举式：4 处条件渲染的 alert 使用者逐个验证"按钮在 alert 内 + size=small"。
     Vue 模板已统一使用 i18n，守卫应钉住翻译 key 与唯一 alert 条件，而不是中文成品文案。
     每个 alert 都用独特属性/条件定位，避免匹配到同文件里的其它提示框。 */
  const USERS: Array<[string, string, string]> = [
    ['src/components/workbench/TryRunner.vue', 'v-if="stepsFailedKind"', "t('try.viewLogs')"],
    ['src/views/ProjectSettingsView.vue', 'v-if="showApplyCard"', "t('projects.settings.copyLink')"],
    ['src/views/ProjectSettingsView.vue', 'v-if="newTokenRaw"', "t('projects.tokens.copy')"],
  ]
  for (const [file, anchor, labelKey] of USERS) {
    const source = read(file)
    /* 切出所有非自闭合 alert 块（el-alert 或内部渲染 el-alert 的 InlineErrorHint）。 */
    const blocks = [...source.matchAll(/<(el-alert|inline-error-hint)\b[\s\S]*?<\/\1>/g)]
      .map((x) => x[0])
    const hit = blocks.find((block) => block.includes(anchor))
    yes(!!hit, `${file} 里含 ${anchor} 的 alert 块切得出来（切不出=守卫失效，必须红）`)
    if (!hit) continue
    const buttons = [...hit.matchAll(/<el-button\b[^>]*size="small"[^>]*>[\s\S]*?<\/el-button>/g)]
      .map((match) => match[0])
    yes(buttons.some((button) => button.includes(labelKey)),
      `${file} 的 ${labelKey} 按钮位于目标 alert 内且声明 size="small"`)
  }

  /* ④ 元断言：3 个唯一 alert 条件与翻译 key 必须仍然存在，防止 USERS 表自身腐烂。 */
  const allSrc = USERS.map(([file]) => read(file)).join('\n')
  const found = USERS.filter(([file, anchor, labelKey]) => {
    const source = read(file)
    return source.includes(anchor) && source.includes(labelKey)
  }).length
  eq(found, 3, `3 处 alert 按钮 key/锚点都仍在源码中（实得 ${found}，有变动要同步本表）`)
}

/* ========= 8) danger 变量的连带影响：表单校验红字 ========= */
{
  /* EP 编译产物里有 36 条规则引用 --el-color-danger，其中包含
     .el-form-item__error（表单校验红字）。改 danger 变量会一并改掉它。
     这条钉住"连带生效"这个事实：注释里必须写明，且值必须达标。
     否则将来有人"顺手"把 danger 改回浅红，本站 107 处校验红字会静默退回 2.90:1。 */
  const m = /--el-color-danger\s*:\s*([^;]+);/.exec(theme)
  const danger = m?.[1]?.trim() ?? ''
  yes(danger !== '', '取得到 --el-color-danger 的值')

  /* 注释必须记录这个连带影响（结论强度要与事实匹配）。
     ⚠️ 锚点必须**长到唯一**：第一版只查 `el-form-item__error`，而我在注释里
     有两处提到它（一处是"说明"、一处是"实测读数"）。变异只删"说明"那行时，
     "实测"那行还能喂饱断言 → 全绿，而我却在文档里写了"1 红"。
     这是第 5 例假绿（范围里有同形态替身）的又一次复发，这次表现为**虚报**。
     改成钉"说明 + 站点 107 处表单校验红字"这个完整事实。 */
  /* 锚点同时钉住**数字口径**：必须是"107 个 el-form-item，其中 25 个带 prop="，
     不是裸的"107 处校验红字" —— 107 是 el-form-item 标签总数，其中 ~76% 没有
     prop=，永远收不到 rules、渲染不出校验红字。用总数当影响面会高估约 4 倍。 */
  yes(/el-form-item__error`（本站 \d+ 个 el-form-item，其中 \d+ 个带 prop=/.test(theme),
     'theme.css 注明了 danger 连带影响 .el-form-item__error，且影响面数字口径正确（el-form-item 总数 + 带 prop 数）')
  yes(!/只影响[^。]*danger 语义（按钮\/tag）/.test(theme),
     '注释里没有"只影响按钮/tag"这种低估表述')

  /* 校验红字在白底上必须达标（EP 的 .el-form-item__error 文字色就是这个变量） */
  if (danger) {
    const ratio = contrast(danger, '#ffffff')
    yes(ratio >= 4.5, `--el-color-danger = ${danger} 配白底 ${ratio.toFixed(2)}:1（表单校验红字同吃这个值，需 ≥4.5:1）`)
  }
  /* 反向：不许把 error 也一起改（那是上一节的明确决策）。
     theme.css 里没有 --el-color-error 定义才算守住；一旦有人加了这个定义就红。 */
  yes(!/--el-color-error\s*:/.test(codeOnly),
     '--el-color-error 仍未被 theme.css 定义（保持 EP 出厂值，守住"不动 error"的决策）')
}

/* ========= 9) 不许组件里再写第二份 alert 内部颜色 ========= */
{
  /* 2026-11-07：全局 alert 已经定稿，组件里再写 `.el-alert__title { color: … }`
     就是第二份实现 —— 两份必然漂移（AiAssistDrawer 曾写死 #b91c1c，
     深色主题下标题是暗红）。允许组件覆盖布局属性（如 word-break），
     只禁止写 color。 */
  const srcDir = fileURLToPath(new URL('../src', import.meta.url))
  const walk = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const full = `${dir}/${entry.name}`
      return entry.isDirectory() ? walk(full) : (entry.name.endsWith('.vue') ? [full] : [])
    })
  const vueFiles = walk(srcDir)
  const offenders: string[] = []
  for (const file of vueFiles) {
    const css = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
    /* 覆盖根节点（.el-alert、.el-alert--error）与内部节点（title/icon/
       description/content）。只查内部节点时，`.try-risk :deep(.el-alert) { color }`
       这种根节点覆盖两个守卫都拦不住（2026-11-07 审计实测）。 */
    for (const m of css.matchAll(/(\.el-alert(?:--[A-Za-z0-9-]+)?(?:__[A-Za-z0-9-]+)?)[^{]*\{([^}]*)\}/g)) {
      if (/(^|;)\s*color\s*:/.test(m[2] ?? '')) {
        offenders.push(`${file.slice(srcDir.length + 1)} → ${m[1]}`)
      }
    }
  }
  yes(vueFiles.length > 50, `扫描到了 .vue 文件（实得 ${vueFiles.length}，为 0=守卫失效）`)
  yes(offenders.length === 0,
    `组件 scoped 中没有给 el-alert 根/内部节点写 color（发现 ${offenders.length} 处${offenders.length ? '：' + offenders.slice(0, 3).join(' / ') : ''}）`)
}

/* ========= 10) 预览错误红条：两个入口逐个用 AST 钉住 ========= */
{
  const zhEx = read('src/locales/zh-CN/exampleEditor.ts')
  const enEx = read('src/locales/en/exampleEditor.ts')

  /* ⚠️ 2026-11-08 第二轮审计：正则按文本切片锁不住「入口是否还活着」——
     加 v-if="false"、把 v-else-if 改成 false、整块注释、挪出放大浮层，
     原断言全绿。改用 SFC AST：注释节点不参与遍历，指令/祖先链都是真结构。 */
  const exampleSfc = parseSfc(read('src/components/workbench/ExampleEditor.vue'))
  yes(exampleSfc.errors.length === 0, 'ExampleEditor 模板能解析（0 错误）')
  const exampleEls = collectElements(exampleSfc.descriptor.template!.ast)
  const hints = exampleEls.filter(({ node }) => node.tag === 'inline-error-hint')
  yes(hints.length === 2,
    `ExampleEditor 的内嵌预览与放大预览都走 InlineErrorHint（实得 ${hints.length} 处）`)

  /* 预览错误标题（2026-11-12）：允许集必须**逐字**列出，不能放宽成
     「包含某键」——否则 `:title="templateErrorText(preview!.error)"`
     （把整段原因塞进标题）也会绿。现在两处统一由 computed 按归因分支
     选短标题（undefined_variable → 最近调用 / 无记录 / 路径参数 / 通用），
     模板绑定只剩这一个标识符；新增形态时必须同时改这里。 */
  const TITLE = "t('exampleEditor.previewFailedTitle')"
  const TITLE_DYNAMIC = 'previewErrorTitle'
  const TITLES = new Set([TITLE, TITLE_DYNAMIC])
  const DETAIL = 'templateErrorText(preview!.error)'
  const LOCATION = "preview!.error!.path ? t('exampleEditor.errPath', { path: preview!.error!.path }) : ''"

  hints.forEach(({ node, ancestors }, i) => {
    const label = `第 ${i + 1} 处预览错误`
    const titleExpr = normExpr(bindExpr(node, 'title'))
    yes(TITLES.has(titleExpr), `${label}有短标题（逐字，未把长文塞进 title；实得 ${titleExpr || '无'}）`)
    yes(normExpr(bindExpr(node, 'detail')) === DETAIL, `${label}把后端原因放 detail（逐字）`)
    yes(normExpr(bindExpr(node, 'location')) === LOCATION, `${label}把 path 作为 location 展示（逐字）`)
    yes(!directiveOf(node, 'if') && !directiveOf(node, 'show'),
      `${label}没有被 v-if/v-show 静默关掉`)
    const errBox = ancestors.find((a) => classOf(a).includes('preview-error'))
    yes(!!errBox, `${label}仍在 .preview-error 容器里`)
    const cond = normExpr(directiveOf(errBox, 'else-if')?.exp?.content
      ?? directiveOf(errBox, 'if')?.exp?.content ?? '')
    yes(cond === 'preview?.error', `${label}的容器仍由 preview?.error 控制（实得 ${cond || '无'}）`)
  })

  /* 两处必须一处在页面内嵌预览、一处在放大浮层；两处都挪走/都挪到同一处都红。 */
  const zoomMasks = hints
    .map(({ ancestors }) => ancestors.find((a) => classOf(a).includes('preview-modal-mask')))
    .filter(Boolean)
  yes(zoomMasks.length === 1,
    `两处分别落在内嵌预览与放大浮层（落在放大浮层内的实得 ${zoomMasks.length} 处）`)
  const zoomCond = normExpr(directiveOf(zoomMasks[0], 'if')?.exp?.content ?? '')
  yes(zoomCond === 'previewZoomed',
    `放大浮层仍由 previewZoomed 控制（实得 ${zoomCond || '无'}）`)

  /* 负向：任何大小写/连字符写法的 el-alert 组件都不许直接出现。
     AST 不认注释；`ElAlert` 与 `el-alert` 归一成同一名字再比。 */
  const rawAlerts = exampleEls.filter(
    ({ node }) => String(node.tag).replace(/-/g, '').toLowerCase() === 'elalert',
  )
  yes(rawAlerts.length === 0,
    `★ExampleEditor 不再直接渲染裸 el-alert（实得 ${rawAlerts.length} 处）`)

  /* 插槽位置用 AST：必须在 el-alert 内，且不在 #title 标题区；注释掉的 slot 不算。 */
  const hintSfc = parseSfc(read('src/components/common/InlineErrorHint.vue'))
  yes(hintSfc.errors.length === 0, 'InlineErrorHint 模板能解析（0 错误）')
  const alerts = collectElements(hintSfc.descriptor.template!.ast)
    .filter(({ node }) => String(node.tag).replace(/-/g, '').toLowerCase() === 'elalert')
  yes(alerts.length === 1, `InlineErrorHint 有唯一 el-alert（实得 ${alerts.length} 处）`)
  const slots = alerts[0]
    ? collectElements(alerts[0].node).filter(({ node }) => node.tag === 'slot')
    : []
  yes(slots.length === 1, `el-alert 内有 1 个默认插槽（实得 ${slots.length} 个）`)
  const slotInTitle = slots.some(({ ancestors }) => ancestors.some((a) => {
    const d = directiveOf(a, 'slot')
    return d && (d.arg?.content ?? d.arg) === 'title'
  }))
  yes(slots.length === 1 && !slotInTitle,
    '★默认插槽在 el-alert 内容区，不在 #title 标题区（插槽内容不会跑进标题）')

  /* 2026-11-08：ApiDetailView 的"无默认兜底"红条已按产品规则移除
     （无默认时最小 id 的模板接替默认，不再有 406 提示），本组只保留
     ExampleEditor 的预览错误红条。 */
  yes(/previewFailedTitle:/.test(zhEx) && /previewFailedTitle:/.test(enEx),
    'zh/en 都有 exampleEditor.previewFailedTitle')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
