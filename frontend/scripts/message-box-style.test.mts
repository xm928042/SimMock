/**
 * MessageBox / Drawer / Notification 的全局「壳」样式守卫（2026-11-07）。
 *
 * 背景：用户实测确认弹窗仍是 EP 原厂窄条（4px 圆角 / 12px 内距 / 18px 标题 /
 * 无头尾分隔线），和系统里 12px 圆角、22px 内距、15px/600 标题的弹窗不是一家人。
 * 修复落在 theme.css 的全局皮肤节 + dark.css 的 token 覆盖，没有改任何调用点，
 * 所以这条守卫必须盯住**选择器与声明**，而不是某个页面是否用了 MessageBox。
 *
 * 跑法：node --experimental-strip-types scripts/message-box-style.test.mts
 * 末行「全部通过」且退出码 0 才算过。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
/** 剥注释：注释里出现的选择器/声明不算数（本项目踩过多次假绿）。 */
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '')
const theme = strip(read('src/styles/theme.css'))
const dark = strip(read('src/styles/dark.css'))

/** 按精确选择器取规则体；不锚定会先命中 `.el-message-box__header` 等前缀。 */
function blockOf(css: string, selector: string): string {
  const esc = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const m = new RegExp(`${esc}\\s*\\{([^}]*)\\}`).exec(css)
  return m?.[1] ?? ''
}

console.log('\n== 1) 新增的浅底状态 token（明暗两套都要有）==')
{
  yes(/--mp-color-warning-soft:\s*#f6efdd/.test(theme), '浅色 --mp-color-warning-soft 已定义')
  yes(/--mp-color-danger-soft:\s*#f7e5e3/.test(theme), '浅色 --mp-color-danger-soft 已定义')
  yes(/--mp-color-warning-soft:\s*rgba\(217,\s*164,\s*65,\s*0?\.15\)/.test(dark),
    '深色 --mp-color-warning-soft 已覆盖（不是沿用浅色纸底）')
  yes(/--mp-color-danger-soft:\s*rgba\(224,\s*106,\s*106,\s*0?\.15\)/.test(dark),
    '深色 --mp-color-danger-soft 已覆盖')
}

console.log('\n== 2) MessageBox 根壳与 el-dialog 同规格 ==')
{
  const box = blockOf(theme, '.el-message-box')
  yes(box !== '', '（前提）theme.css 有 .el-message-box 根规则')
  yes(/--el-messagebox-width:\s*460px/.test(box), '宽度 460px（EP 默认 420 太窄）')
  yes(/--el-messagebox-border-radius:\s*var\(--mp-radius-lg\)/.test(box),
    '圆角走 --mp-radius-lg（与 .el-dialog 12px 同档）')
  yes(/--el-messagebox-box-shadow:\s*var\(--mp-shadow-lg\)/.test(box),
    '阴影走 --mp-shadow-lg（与 .el-dialog 同档）')
  yes(/--el-messagebox-padding-primary:\s*0/.test(box),
    '★根 padding 清零（否则头/脚分隔线缩在 12px 内，形成「框里还有一圈框」）')
  yes(/max-width:\s*min\(var\(--el-messagebox-width\),\s*calc\(100vw\s*-\s*32px\)\)/.test(box),
    '★max-width 用 min(460px, 100vw-32px)（只写 calc 会让 width:100% 铺满视口，实测 1248px）')
}

console.log('\n== 3) 头 / 内容 / 脚三段式 ==')
{
  const header = blockOf(theme, '.el-message-box__header')
  yes(/padding:\s*18px 22px/.test(header), '头部内距 18px 22px（对齐 .el-dialog__header）')
  yes(/border-bottom:\s*1px solid var\(--mp-color-border-light\)/.test(header),
    '头部有分隔线')
  yes(/font-weight:\s*600/.test(blockOf(theme, '.el-message-box__title')),
    '标题 600 字重（EP 原厂 400）')

  const content = blockOf(theme, '.el-message-box__content')
  yes(/padding:\s*22px/.test(content), '内容内距 22px（对齐 .el-dialog__body）')

  const btns = blockOf(theme, '.el-message-box__btns')
  yes(/padding:\s*14px 22px/.test(btns), '按钮区 14px 22px（对齐 .el-dialog__footer）')
  yes(/border-top:\s*1px solid var\(--mp-color-border-light\)/.test(btns),
    '按钮区有分隔线')
  yes(/gap:\s*8px/.test(btns), '按钮间距走 gap 8px')
  yes(/\.el-message-box__btns \.el-button \+ \.el-button\s*\{[^}]*margin-left:\s*0/.test(theme),
    '相邻按钮 margin-left 清零（不与 gap 叠加）')
}

console.log('\n== 4) 状态图标：36px 圆托 + 系统状态 token ==')
{
  const status = blockOf(theme, '.el-message-box__status')
  yes(/width:\s*36px/.test(status) && /height:\s*36px/.test(status),
    '状态图标 36×36（EP 原厂 24px 裸图标）')
  yes(/border-radius:\s*50%/.test(status), '状态图标是圆形浅底')
  for (const [type, token] of [
    ['warning', '--mp-color-warning'],
    ['error', '--mp-color-danger'],
    ['success', '--mp-color-success'],
  ] as const) {
    const rule = blockOf(theme, `.el-message-box__status.el-message-box-icon--${type}`)
    yes(new RegExp(`color:\\s*var\\(${token}\\)`).test(rule),
      `${type} 图标用 ${token}（不是 EP 原厂色）`)
    yes(new RegExp(`background:\\s*var\\(${token}-soft\\)`).test(rule),
      `${type} 图标底用 ${token}-soft`)
  }
  yes(/padding-top:\s*6px/.test(theme),
    '有图标时正文下沉 6px 与圆托视觉居中（status + message 选择器）')
}

console.log('\n== 5) 深色只换 token，不复制第二份形状 ==')
{
  const darkBox = blockOf(dark, ':root[data-theme="dark"] .el-message-box')
  yes(/background:\s*var\(--mp-color-bg-card\)/.test(darkBox), '深色弹窗底走 bg-card')
  yes(/border-color:\s*var\(--mp-color-border\)/.test(darkBox),
    '★深色只覆盖 border-color（宽度/圆角/阴影留在 theme.css，避免两份实现漂移）')
  yes(!/border-radius|padding|box-shadow/.test(darkBox),
    '★深色块不重复定义圆角/内距/阴影')
}

console.log('\n== 6) 同族浮层：Drawer 头部 / Notification 字阶 ==')
{
  const dh = blockOf(theme, '.el-drawer__header')
  yes(/margin-bottom:\s*0/.test(dh), '抽屉头 margin-bottom 清零（改用分隔线）')
  yes(/padding:\s*18px 22px/.test(dh), '抽屉头内距与 dialog 同档')
  yes(/border-bottom:\s*1px solid var\(--mp-color-border-light\)/.test(dh),
    '抽屉头有分隔线（浅色也补上，原先只有深色有）')
  const dt = blockOf(theme, '.el-drawer__title')
  yes(/font-size:\s*15px/.test(dt) && /font-weight:\s*600/.test(dt),
    '抽屉标题 15px/600（EP 原厂 16px/400）')
  const nt = blockOf(theme, '.el-notification__title')
  yes(/font-size:\s*15px/.test(nt) && /font-weight:\s*600/.test(nt),
    '通知标题 15px/600（与卡片字阶一致）')

  /* 反向：这些形状若被改回 EP 原厂值，守卫必须红。 */
  yes(!/--el-messagebox-width:\s*420px/.test(theme),
    '★反向：MessageBox 宽度没有被改回 EP 原厂 420px')
  yes(!/\.el-message-box\s*\{[^}]*padding:\s*12px/.test(theme),
    '★反向：根节点没有被改回 EP 原厂 12px 内距')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
