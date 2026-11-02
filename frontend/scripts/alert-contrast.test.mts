/**
 * el-alert 皮肤守卫（2026-10-28，用户实报「样式与系统风格不符」）
 *
 * 缺陷：全站 29 处 el-alert 从未被覆盖文字色，EP 出厂默认四色在浅底上全部
 * 低于 WCAG AA 的 4.5:1（error 2.61 / warning 2.04 / success 2.08 / info 2.53），
 * 且标题 16px 比系统正文（12–13px）大一级 —— 一屏 12px 文字里最跳的那条
 * 偏偏最难读清。
 *
 * 修法：theme.css 加全局 `.el-alert` 皮肤（只对 alert 定向，不动
 * --el-color-error 等四个变量 —— 那四个被 62–67 个 EP 组件引用，改了会把
 * 全站 42 个 danger 按钮和 46 个语义色 tag 一起染色）。
 *
 * 本文件钉三件事：
 *   ① theme.css 里四种 type 的文字色都必须是已达标的具体色值；
 *   ② 标题字号必须是 13px 且选择器带 .with-description（EP 对「有 default
 *      插槽」的 alert 用 (0,2,0) 特异度，只写单类会被静默压住 —— 实测踩过：
 *      颜色都生效了，唯独字号停在 16px）；
 *   ③ 不许有人改回 --el-color-error/warning/success/info（那会溢出到按钮/tag）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import zhCN from '../src/locales/zh-CN.ts'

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

function eq(actual: unknown, expected: unknown, label: string) {
  if (actual === expected) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); console.error(`  期望 "${expected}"，实得 "${actual}"`); fails++ }
}

const read = (rel: string): string =>
  readFileSync(fileURLToPath(new URL(`../${rel}`, import.meta.url)), 'utf8')

/** Resolve the Vue i18n keys used inside alert buttons; source templates are no longer CJK literals. */
const zhText = (key: string): string => {
  const value = key.split('.').reduce<unknown>(
    (node, part) => (
      node && typeof node === 'object'
        ? (node as Record<string, unknown>)[part]
        : undefined
    ),
    zhCN as unknown,
  )
  return typeof value === 'string' ? value : ''
}
const translationUse = (key: string): RegExp => {
  const escaped = key.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\const read = (rel: string): string =>
  readFileSync(fileURLToPath(new URL(`../${rel}`, import.meta.url)), 'utf8')
')
  return new RegExp(`\\\\bt\\\\(['"]${escaped}['"]\\\\)`)
}

const theme = read('src/styles/theme.css')

/* ⚠️ 判 CSS「有没有出现某个声明」必须用 codeOnly（剥掉注释），不能用 theme：
   theme.css 的注释里大量引用变量名与字面量来说明"我们**没有**改什么"
   （如「不写成 .el-alert .el-button--small」「若想加 --el-color-error: …」），
   不剥就会命中自己的注释 —— 2026-10-28 实测：只在注释里写一句带
   `--el-color-error: #dc2626;` 的说明，两条"未定义"断言立刻假红，代码完全无辜。
   同族问题在组 7 表现为假红，在别处表现为假绿，见文件头注释。 */
const codeOnly = theme.replace(/\/\*[\s\S]*?\*\//g, '')

console.log('\n== 1) 四种 type 的文字色都换成达标色 ==')
{
  /* 这些值是 2026-10-28 用 WCAG 相对亮度算过的（见报告），换任何一个
     都要重算：阈值 4.5:1（AA 正文）。 */
  const expect: [string, string][] = [
    ['error', '--mp-chip-delete'],      /* #b91c1c on #fef0f0 = 5.83:1 */
    ['warning', '--mp-chip-template'],  /* #b45309 on #fdf6ec = 4.68:1 */
    ['success', '--mp-chip-get'],       /* #15803d on #f0f9eb = 4.65:1 */
    ['info', '--mp-on-soft-info'],      /* #1d4ed8 on #ecf5ff = 6.09:1 */
  ]
  for (const [type, token] of expect) {
    const re = new RegExp(
      `\\.el-alert--${type}\\.is-light[^{]*\\{[^}]*color:\\s*var\\(${token}\\)`
    )
    yes(re.test(theme), `.el-alert--${type}.is-light 文字色用 var(${token})`)
    /* description 是正文，必须与标题同色（EP 默认只给标题上色） */
    const reDesc = new RegExp(
      `\\.el-alert--${type}\\.is-light \\.el-alert__description[^{]*\\{[^}]*color:\\s*var\\(${token}\\)`
    )
    yes(reDesc.test(theme), `.el-alert--${type}.is-light 的 description 同色`)
  }
}

console.log('\n== 2) 标题字号 13px，且选择器带 .with-description ==')
{
  /* ⚠️ 这条是特异度陷阱：EP 对「有 default 插槽」的 alert 用的是
     `.el-alert__title.with-description`（特异度 (0,2,0)）。只写
     `.el-alert__title`（(0,1,0)）会被压住，字号静默保持 16px。
     实测：颜色全部生效、唯独字号不改，查祖先链才发现整条链都是
     body 继承的 16px。所以两个选择器都必须出现在同一条规则里。 */
  const re = /\.el-alert__title,\s*\n\s*\.el-alert__title\.with-description\s*\{[^}]*font-size:\s*13px/s
  yes(re.test(theme), '标题规则同时含 .el-alert__title 与 .with-description，字号 13px')
  const m = /\.el-alert__title,\s*\n\s*\.el-alert__title\.with-description\s*\{([^}]*)\}/s.exec(theme)
  yes(!!m && /font-size:\s*13px/.test(m[1] ?? ''), '该规则体内确实是 font-size: 13px')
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
     穷举全仓 <el-alert> 块后确认**共 4 处**。已退回宽选择器。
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

  /* ③ 枚举式：4 处使用者逐个验证"在 alert 块内 + 声明 size=small"。
     这才是能防住再次收窄的守卫 —— 它钉的是**覆盖关系**，不是某一处细节。
     ⚠️ 每条都必须真的切出 el-alert 块；切不出就红，不能默认放行（假绿）。 */
  const USERS: Array<[string, string]> = [
    ['src/components/workbench/TryRunner.vue', 'try.viewLogs'],
    ['src/views/ApiDetailView.vue', 'apiDetail.createFallback'],
    ['src/views/ProjectSettingsView.vue', 'projects.settings.copyLink'],
    ['src/views/ProjectSettingsView.vue', 'projects.tokens.copy'],
  ]
  const hasSmallButtonForKey = (block: string, key: string): boolean => {
    const keyRe = translationUse(key)
    const buttons = [...block.matchAll(/<el-button\\b[\\s\\S]*?<\\/el-button>/g)]
      .map((match) => match[0])
    return buttons.some((button) =>
      /<el-button\\b[^>]*\\bsize="small"/.test(button) && keyRe.test(button),
    )
  }
  for (const [file, key] of USERS) {
    const src = read(file)
    /* 切出所有非自闭合 el-alert 块；按 i18n key 定位，不依赖已迁移掉的中文字面量。 */
    const blocks = [...src.matchAll(/<el-alert\\b[\\s\\S]*?<\\/el-alert>/g)]
      .map((match) => match[0])
    const keyRe = translationUse(key)
    const hit = blocks.find((block) => keyRe.test(block))
    yes(zhText(key).length > 0, `${file} 的 i18n key ${key} 在 zh-CN 语言包中可解析`)
    yes(!!hit, `${file} 中 ${key} 位于 el-alert 块内`)
    if (!hit) continue
    yes(hasSmallButtonForKey(hit, key),
      `${file} 的 ${key} 按钮位于 el-alert 内且声明 size="small"`)
  }

  /* 元断言：4 个独立的 i18n 文案键仍各自落在 alert 块内。 */
  const found = USERS.filter(([file, key]) => {
    const src = read(file)
    const blocks = [...src.matchAll(/<el-alert\\b[\\s\\S]*?<\\/el-alert>/g)]
      .map((match) => match[0])
    return blocks.some((block) => translationUse(key).test(block))
  }).length
  eq(found, 4, `4 个 alert 内按钮 i18n key 都仍存在（实得 ${found}）`)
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

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
