import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import postcss from 'postcss'

function parseHex(raw: string): [number, number, number] {
  const m = raw.trim().match(/^#([0-9a-f]{6})$/i)
  assert.ok(m, `expected 6-digit hex color, got ${raw}`)
  return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16)) as [number, number, number]
}

function linearize(channel: number): number {
  const v = channel / 255
  return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
}

function luminance(rgb: [number, number, number]): number {
  return 0.2126 * linearize(rgb[0]) + 0.7152 * linearize(rgb[1]) + 0.0722 * linearize(rgb[2])
}

function contrast(a: [number, number, number], b: [number, number, number]): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

const ALLOWED_PROPS = new Set([
  'font-size',
  'font-weight',
  'letter-spacing',
  'line-height',
  '--el-font-weight-primary',
  '--el-alert-title-font-size',
  '--el-alert-title-with-description-font-size',
  '--el-alert-description-font-size',
  '--mp-color-text-secondary',
  '--mp-color-text-placeholder',
])

const FORBIDDEN_SELECTOR_RE = [
  /\.el-icon(?![\w-])/,
  /\.pe-icon(?![\w-])/,
  /\.lg-cd-arrow(?![\w-])/,
  /\.mock-url-copy-icon(?![\w-])/,
  /\.monaco-editor(?![\w-])/,
  /\.mono(?![\w-])/,
  /\.json-snippet(?![\w-])/,
  /\.diff-cell(?![\w-])/,
  /(?:^|[\s>+~,(])(?:pre|code)(?![\w-])/,
  /\[\s*class[^[\]]*icon/i,
]

export function validateWindowsTypography(main: string, css: string): void {
  // 1. main.ts 平台标记、DEV 门控与导入顺序
  assert.match(main, /is-win/)
  assert.match(main, /styles\/windows\.css/)

  const mainNoComments = main
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/\/\/.*$/gm, '')
  const iTheme = mainNoComments.indexOf("import './styles/theme.css'")
  const iDark = mainNoComments.indexOf("import './styles/dark.css'")
  const iWin = mainNoComments.indexOf("import './styles/windows.css'")
  assert.ok(iTheme >= 0 && iDark > iTheme, 'dark.css must be imported after theme.css')
  assert.ok(iWin > iDark, 'windows.css must be imported after dark.css')

  const iDatasetTheme = mainNoComments.indexOf('document.documentElement.dataset.theme')
  const iAddWin = mainNoComments.indexOf("document.documentElement.classList.add('is-win')")
  const iCreateApp = mainNoComments.indexOf('createApp(App)')
  assert.ok(
    iDatasetTheme >= 0 && iAddWin > iDatasetTheme && iCreateApp > iAddWin,
    'is-win class must be added after dataset.theme and before createApp(App)',
  )
  assert.match(
    mainNoComments,
    /import\.meta\.env\.DEV\s*&&\s*new URLSearchParams\(window\.location\.search\)\.has\(['"]win['"]\)/,
    '?win preview flag must be gated by import.meta.env.DEV',
  )

  // 2. 核心选择器覆盖存在性（剥注释后检查）
  const cssNoComments = css.replace(/\/\*[\s\S]*?\*\//g, '')
  for (const selector of ['.el-table th.el-table__cell', '.el-button--small', '.nav-group', '.proj-sub']) {
    assert.ok(cssNoComments.includes(selector), `windows.css 缺少 ${selector} 覆盖`)
  }

  // 3. PostCSS 结构与声明安全断言
  assert.ok(!/:root\.is-win\b/.test(cssNoComments), 'windows.css must use html.is-win rather than :root.is-win')
  assert.ok(!/!important/i.test(cssNoComments), 'windows.css must not use !important')

  const root = postcss.parse(css)
  root.walkAtRules((atRule) => {
    assert.fail(`at-rules (@${atRule.name}) are disallowed in windows.css`)
  })
  let ruleCount = 0
  const rootVars = new Map<string, string>()

  root.walkRules((rule) => {
    ruleCount++
    for (const rawSel of rule.selectors) {
      const sel = rawSel.trim()
      assert.ok(
        /^html\.is-win(?:$|[\s.:[>+~])/.test(sel),
        `selector must be scoped under html.is-win: ${sel}`,
      )
      assert.ok(
        !/:root/.test(sel),
        `selector must not use :root (would equal dark.css specificity): ${sel}`,
      )
      for (const re of FORBIDDEN_SELECTOR_RE) {
        assert.ok(!re.test(sel), `forbidden icon/code selector in windows.css: ${sel}`)
      }
    }

    const isRootWinRule = rule.selectors.length === 1 && rule.selectors[0].trim() === 'html.is-win'
    rule.walkDecls((decl) => {
      assert.ok(!decl.important, `declaration must not use !important: ${decl.prop}: ${decl.value}`)
      const prop = decl.prop.trim()
      const isAllowed = ALLOWED_PROPS.has(prop) || prop.startsWith('--win-')
      assert.ok(isAllowed, `disallowed CSS property in windows.css: ${prop} (on ${rule.selector})`)

      if ((prop === '--mp-color-text-secondary' || prop === '--mp-color-text-placeholder') && !isRootWinRule) {
        assert.fail(`${prop} may only be declared on bare html.is-win (found on ${rule.selector})`)
      }

      if (prop === 'font-weight') {
        const w = decl.value.trim()
        assert.ok(w === '400' || w === '700', `font-weight must be 400 or 700 on Windows, got ${w} (${rule.selector})`)
      }
      if (isRootWinRule && prop.startsWith('--')) {
        rootVars.set(prop, decl.value.trim())
      }
    })
  })

  assert.ok(ruleCount >= 20, `expected >= 20 CSS rules in windows.css, got ${ruleCount}`)

  // 4. WCAG 对比度实算（在 --mp-color-bg-soft #f1f5f9 灰底上 >= 4.5:1）
  const softBg = parseHex('#f1f5f9')
  for (const token of ['--mp-color-text-secondary', '--mp-color-text-placeholder']) {
    const val = rootVars.get(token)
    assert.ok(val, `html.is-win must define ${token}`)
    const ratio = contrast(parseHex(val), softBg)
    assert.ok(ratio >= 4.5, `${token} (${val}) on #f1f5f9 contrast ${ratio.toFixed(2)}:1 < 4.5:1`)
  }
}

const isEntry = process.argv[1] && import.meta.url.endsWith(process.argv[1].replace(/\\/g, '/'))
if (isEntry) {
  const main = readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../src/styles/windows.css', import.meta.url), 'utf8')
  validateWindowsTypography(main, css)
  console.log('windows-type: platform hook, import, PostCSS safety and contrast guards passed')
}
