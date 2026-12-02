/**
 * 控件外观守则（2026-11-25 用户裁决）：
 *   1) 「各页面的按钮颜色统一按审计日志页（中性描边）保持一致，
 *      不要红色、黄色等炸眼的颜色。」
 *   2) 「下拉列表高度也没统一。」
 *
 * 落地口径：
 *   - 页面/工具栏的破坏性动作不再用 danger/warning 描边按钮，统一中性描边
 *     （图标 + 文案表达语义，确认弹窗负责最后的警示）。
 *   - 行内删除图标走 theme.css 的 .mp-icon-danger：静止中性灰，悬停才转红。
 *   - 下拉菜单行高统一 32px（= 默认按钮高度）；各菜单可保留自己的字号，
 *     但不得再改竖向 padding 造出 30 / 37 / 34 之类的第二套高度。
 *
 * 为什么要有这条守卫：用户已多次反馈「红色按钮炸裂」「高度没统一」，
 * 而这些都是模板字符串，没有运行时测试能发现；这里直接扫源码固化成门禁。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ui-control-policy.test.mts
 */
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const srcDir = `${root}src`

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = `${dir}/${e.name}`
    return e.isDirectory() ? walk(p) : e.name.endsWith('.vue') ? [p] : []
  })
}
function cssBlock(css: string, selector: string): string {
  const i = css.indexOf(selector)
  if (i < 0) return ''
  const open = css.indexOf('{', i)
  const close = css.indexOf('}', open)
  return open < 0 || close < 0 ? '' : css.slice(open + 1, close)
}

/* ---------- 1) 全仓 el-button 不得再用 danger / warning ---------- */
{
  const hits: string[] = []
  const menuHits: string[] = []
  for (const abs of walk(srcDir)) {
    const rel = abs.slice(root.length)
    // 注释里的示例代码不算：只扫真实模板
    const text = readFileSync(abs, 'utf8').replace(/<!--[\s\S]*?-->/g, '')
    for (const m of text.matchAll(/<el-button\b[^>]*>/g)) {
      const tag = m[0]
      const line = text.slice(0, m.index).split('\n').length
      const bad =
        /(?<![\w:-])type="(?:danger|warning)"/.test(tag) ||
        /:type="[^"]*'(?:danger|warning)'/.test(tag) ||
        /class="[^"]*\bis-danger\b/.test(tag)
      if (bad) hits.push(`${rel}:${line}: ${tag.replace(/\s+/g, ' ')}`)
    }
    // 菜单项同样属于「按钮颜色」：登录/退出、批量删除都不得红字常驻
    for (const m of text.matchAll(/<el-dropdown-item\b[^>]*>/g)) {
      if (/class="[^"]*\bis-danger\b/.test(m[0])) {
        const line = text.slice(0, m.index).split('\n').length
        menuHits.push(`${rel}:${line}: ${m[0].replace(/\s+/g, ' ')}`)
      }
    }
  }
  yes(hits.length === 0, '全仓 <el-button> 无 danger/warning 静态或动态类型')
  for (const h of hits) console.error(`    ✗ ${h}`)
  yes(menuHits.length === 0, '全仓 <el-dropdown-item> 无 is-danger 红字常驻')
  for (const h of menuHits) console.error(`    ✗ ${h}`)
}

/* ---------- 2) .mp-icon-danger 的「静止中性」口径仍在 ---------- */
{
  const css = readFileSync(`${root}src/styles/theme.css`, 'utf8')
  const block = cssBlock(css, '.mp-icon-danger,')
  yes(!!block, 'theme.css 有 .mp-icon-danger 规则')
  yes(/color:\s*var\(--mp-color-text-secondary\)/.test(block),
    '★.mp-icon-danger 静止色是中性 secondary（不是 danger 红）')
  yes(/\.el-button\.is-link\.mp-icon-danger/.test(css),
    '.mp-icon-danger 覆盖 el-button link 的出厂 type 色')
  yes(/\.el-button\.is-text\.mp-icon-danger/.test(css),
    '.mp-icon-danger 覆盖 el-button text 的出厂 type 色')
  yes(/\.mp-icon-danger[^{]*:hover[^{]*\{[^}]*color:\s*var\(--mp-color-danger\)/.test(css),
    '★.mp-icon-danger 悬停才转 danger 红（保留破坏性提示）')
}

/* ---------- 3) 下拉列表行高统一 32px ---------- */
{
  const theme = readFileSync(`${root}src/styles/theme.css`, 'utf8')
  const dd = cssBlock(theme, '.el-dropdown-menu__item {')
  yes(/min-height:\s*32px/.test(dd), '★.el-dropdown-menu__item 统一 min-height:32px')
  yes(/box-sizing:\s*border-box/.test(dd),
    '★item 切成 border-box（content-box 下 min-height 会叠加 padding，实测 42px）')
  yes(/align-items:\s*center/.test(dd), '.el-dropdown-menu__item 垂直居中（高度变化不靠 padding）')
  const sel = cssBlock(theme, '.el-select-dropdown__item {')
  yes(/height:\s*32px/.test(sel) && /line-height:\s*32px/.test(sel),
    '★.el-select-dropdown__item 与菜单行同为 32px')

  /* 两个自定义 popper 只允许改字号/横向留白：竖向 padding 会把行高顶回 37/30 */
  const shell = readFileSync(`${root}src/components/AppShell.vue`, 'utf8')
  const userItem = cssBlock(shell, '.user-dropdown .el-dropdown-menu__item {')
  yes(!!userItem, 'AppShell 账户菜单 item 规则可读取（前置）')
  yes(/padding:\s*0\s+12px\s*!important/.test(userItem),
    '★账户菜单不靠竖向 padding 撑高（padding: 0 12px）')
  yes(/margin:\s*0;/.test(userItem), '账户菜单 item 无额外纵向 margin（行高才是行距）')

  const dock = readFileSync(`${root}src/components/assistant/AiAssistantDock.vue`, 'utf8')
  const batch = /\.tsc-batch-popper \.el-dropdown-menu__item\)\s*\{([^}]*)\}/.exec(dock)?.[1] ?? ''
  yes(!!batch, 'AI 批量 popper item 规则可读取（前置）')
  yes(/padding:\s*0\s+12px/.test(batch),
    '★AI 批量菜单不靠 6px 竖向 padding 压出 30px 行高')
}

console.log(`\n${fails === 0 ? '全部通过' : '有失败'}：${pass} 条通过 / ${fails} 条失败`)
process.exit(fails === 0 ? 0 : 1)
