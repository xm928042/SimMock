/**
 * 浏览器与跨平台兼容守卫（Windows / macOS / Chrome 87–109）。
 *
 * 1. dvh 视口单位在 Chromium < 108 不受支持，每处使用前必须带 vh/100% 兜底。
 * 2. color-mix() 在 Chromium < 111 不受支持，每处使用前必须带同属性 CSS 变量/颜色兜底。
 * 3. Chromium <= 116 的 button UA 默认 `align-items: flex-start`，flex column 卡片按钮
 *    （ThemePreferenceTab `.tp-card`、AiAssistantDock `.welcome-caps button`）必须显式 `align-items: stretch`。
 * 4. 字体栈使用静态 Inter + 原生系统中文，禁用 Noto Sans SC Variable 与 `font-synthesis-weight: none`，
 *    密码框显式绑定西文比例字体避免 U+2022 全角圆点拉宽间隔。
 * 5. Vite 构建配置声明 `cssTarget: 'chrome87'`。
 */
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { monacoChrome87CompatPlugin, patchMonacoFindSectionHeaders } from '../monacoCompat.mjs'

const root = fileURLToPath(new URL('..', import.meta.url))
const srcDir = join(root, 'src')

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) {
    pass++
    console.log(`✓ ${label}`)
  } else {
    console.error(`✗ ${label}`)
    fails++
  }
}

function readRel(rel: string): string {
  return readFileSync(join(root, rel), 'utf8')
}

function extractCss(filePath: string): string {
  const raw = readFileSync(filePath, 'utf8')
  if (!filePath.endsWith('.vue')) return raw
  const blocks: string[] = []
  for (const m of raw.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/gi)) {
    blocks.push(m[1])
  }
  return blocks.join('\n')
}

function stripCssComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '')
}

function extractLeafBlocks(
  css: string,
  inSupportsDvh = false,
): { selector: string; body: string; inSupportsDvh: boolean }[] {
  const clean = stripCssComments(css)
  const out: { selector: string; body: string; inSupportsDvh: boolean }[] = []
  let i = 0
  while (i < clean.length) {
    const brace = clean.indexOf('{', i)
    if (brace < 0) break
    const header = clean.slice(i, brace).trim()
    let depth = 1
    let j = brace + 1
    while (j < clean.length && depth > 0) {
      if (clean[j] === '{') depth++
      else if (clean[j] === '}') depth--
      j++
    }
    const inner = clean.slice(brace + 1, j - 1)
    if (header.startsWith('@media') || header.startsWith('@supports')) {
      const supportsDvh = inSupportsDvh || /^@supports\s*\([^)]*\bdvh\b/i.test(header) || /^@supports\s*\([^)]*\d+dvh\b/i.test(header)
      out.push(...extractLeafBlocks(inner, supportsDvh))
    } else if (!header.startsWith('@')) {
      out.push({ selector: header, body: inner, inSupportsDvh })
    }
    i = j
  }
  return out
}

console.log('== 1) dvh 必须带 vh/100% 兜底 ==')
{
  const cssFiles = (readdirSync(srcDir, { recursive: true }) as string[])
    .filter((p) => /\.(vue|css)$/.test(p))
    .sort()
  let dvhDeclCount = 0
  for (const rel of cssFiles) {
    const blocks = extractLeafBlocks(extractCss(join(srcDir, rel)))
    const dvhBlocks = blocks.filter((b) => /\d+dvh\b/i.test(b.body))
    for (const blk of dvhBlocks) {
      const decls = blk.body.split(';').map((d) => d.trim()).filter(Boolean)
      for (let idx = 0; idx < decls.length; idx++) {
        if (!/\d+dvh\b/i.test(decls[idx])) continue
        dvhDeclCount++
        const prop = decls[idx].split(':', 1)[0].trim().toLowerCase()
        const hasInlineFallback = decls
          .slice(0, idx)
          .some((prev) => {
            const prevProp = prev.split(':', 1)[0].trim().toLowerCase()
            const prevVal = prev.slice(prev.indexOf(':') + 1).trim()
            return prevProp === prop && (/\d+vh\b/i.test(prevVal) || /\b100%\b/.test(prevVal))
          })
        const hasSupportsFallback = blk.inSupportsDvh && blocks.some(
          (other) => !other.inSupportsDvh && other.selector === blk.selector
            && new RegExp(`${prop}\\s*:[^;]*\\d+vh\\b`, 'i').test(other.body),
        )
        yes(hasInlineFallback || hasSupportsFallback, `src/${rel} [${blk.selector}] 的 ${prop}:*dvh 前有 vh/100% 兜底`)
      }
    }
  }
  yes(dvhDeclCount > 0, `共检出 ${dvhDeclCount} 处 dvh 声明并验证兜底`)
}

console.log('\n== 2) color-mix() 必须带同属性兜底 ==')
{
  const files = (readdirSync(srcDir, { recursive: true }) as string[])
    .filter((p) => /\.(vue|css)$/.test(p))
    .sort()
  let mixCount = 0
  for (const rel of files) {
    const full = join(srcDir, rel)
    const blocks = extractLeafBlocks(extractCss(full))
    for (const blk of blocks) {
      if (!/color-mix\(/i.test(blk.body)) continue
      const decls = blk.body.split(';').map((d) => d.trim()).filter(Boolean)
      for (let idx = 0; idx < decls.length; idx++) {
        if (!/color-mix\(/i.test(decls[idx])) continue
        mixCount++
        const prop = decls[idx].split(':', 1)[0].trim().toLowerCase()
        const hasFallback = decls
          .slice(0, idx)
          .some((prev) => {
            const prevProp = prev.split(':', 1)[0].trim().toLowerCase()
            const prevVal = prev.slice(prev.indexOf(':') + 1).trim()
            return prevProp === prop && !/color-mix\(/i.test(prevVal) && prevVal.length > 0
          })
        yes(hasFallback, `src/${rel} [${blk.selector}] 的 ${prop}:color-mix(...) 前有同属性兜底`)
      }
    }
  }
  yes(mixCount > 0, `共检出 ${mixCount} 处 color-mix() 并验证兜底`)
}

console.log('\n== 3) flex-column 卡片按钮显式 align-items: stretch ==')
{
  const tp = stripCssComments(extractCss(join(root, 'src/components/preferences/ThemePreferenceTab.vue')))
  const tpCard = /\.tp-card\s*\{([^}]*)\}/.exec(tp)?.[1] ?? ''
  const tpCardHd = /\.tp-card-hd\s*\{([^}]*)\}/.exec(tp)?.[1] ?? ''
  const tpSwatch = /\.tp-swatch\s*\{([^}]*)\}/.exec(tp)?.[1] ?? ''
  yes(/align-items:\s*stretch/.test(tpCard), 'ThemePreferenceTab .tp-card 显式 align-items: stretch')
  yes(/width:\s*100%/.test(tpCardHd), 'ThemePreferenceTab .tp-card-hd 显式 width: 100%')
  yes(/width:\s*100%/.test(tpSwatch), 'ThemePreferenceTab .tp-swatch 显式 width: 100%')

  const dock = stripCssComments(extractCss(join(root, 'src/components/assistant/AiAssistantDock.vue')))
  const welcomeBtn = /\.welcome-caps\s+button\s*\{([^}]*)\}/.exec(dock)?.[1] ?? ''
  yes(/align-items:\s*stretch/.test(welcomeBtn), 'AiAssistantDock .welcome-caps button 显式 align-items: stretch')
}

console.log('\n== 4) 字体栈、密码框比例圆点与 Vite cssTarget ==')
{
  const theme = stripCssComments(readRel('src/styles/theme.css'))
  const fontVar = /--mp-font-sans\s*:\s*([^;]+);/.exec(theme)?.[1] ?? ''
  yes(fontVar.trim().startsWith("'Inter'"), '--mp-font-sans 以 Inter 开头')
  yes(!/Noto Sans SC Variable/i.test(theme), 'theme.css 不再引用 Noto Sans SC Variable')
  yes(!/font-synthesis-weight\s*:\s*none/i.test(theme), 'theme.css 移除 font-synthesis-weight: none')
  const pwdRule = /input\[type=['"]password['"]\]\s*\{([^}]*)\}/.exec(theme)?.[1] ?? ''
  yes(/font-family\s*:[^;]*'Inter'/.test(pwdRule), "input[type='password'] 显式使用西文比例字体栈")
  yes(/input\[type=['"]password['"]\]::placeholder\s*\{[^}]*font-family\s*:\s*var\(--mp-font-sans\)/.test(theme),
    "input[type='password']::placeholder 恢复使用 --mp-font-sans")

  const mainTs = stripCssComments(readRel('src/main.ts')).replace(/\/\/.*$/gm, '')
  yes(!/@fontsource-variable\/noto-sans-sc/.test(mainTs), 'main.ts 不再导入 noto-sans-sc variable')
  for (const w of ['400', '500', '600', '700']) {
    yes(mainTs.includes(`@fontsource/inter/latin-${w}.css`), `main.ts 导入 @fontsource/inter/latin-${w}.css`)
  }

  const viteCfg = readRel('vite.config.ts')
  yes(/cssTarget\s*:\s*['"]chrome87['"]/.test(viteCfg), "vite.config.ts 配置 cssTarget: 'chrome87'")
}

console.log('\n== 5) Monaco Chrome 87 / V8 8.7 兼容 ==')
{
  const srcPath = join(
    root,
    'node_modules/monaco-editor/esm/vs/editor/common/services/findSectionHeaders.js',
  )
  const raw = readFileSync(srcPath, 'utf8')
  const patched = patchMonacoFindSectionHeaders(raw)
  yes(!/,\s*['"]d['"]\s*\)/.test(patched), 'patchMonacoFindSectionHeaders 剥离 RegExp d 标志')
  yes(!/\.indices\b/.test(patched), 'patchMonacoFindSectionHeaders 剥离 match.indices')

  const execCode = `${patched.replace(/export\s+function\s+findSectionHeaders/, 'function findSectionHeaders')}\nreturn findSectionHeaders;`
  const findSectionHeaders = new Function(execCode)() as (
    model: { getLineCount: () => number; getLineContent: (n: number) => string },
    options: { findRegionSectionHeaders: boolean; findMarkSectionHeaders: boolean; foldingRules?: { markers?: { start: RegExp } } },
  ) => Array<{ range: { startLineNumber: number; startColumn: number; endLineNumber: number; endColumn: number }; text: string; hasSeparatorLine: boolean; shouldBeInComments: boolean }>

  const lines = [
    '// MARK: Section A',
    '// MARK:   ',
    '// MARK: --- Section B',
    '// normal comment',
  ]
  const mockModel = {
    getLineCount: () => lines.length,
    getLineContent: (n: number) => lines[n - 1],
  }
  const actual = findSectionHeaders(mockModel, {
    findRegionSectionHeaders: false,
    findMarkSectionHeaders: true,
  })
  const nativeRe = new RegExp('\\bMARK:\\s*(.*)$', 'd')
  const native0 = nativeRe.exec(lines[0])!
  const native2 = nativeRe.exec(lines[2])!
  assert.deepEqual(actual, [
    {
      range: {
        startLineNumber: 1,
        startColumn: native0.indices![1][0] + 1,
        endLineNumber: 1,
        endColumn: native0.indices![1][1] + 1,
      },
      text: 'Section A',
      hasSeparatorLine: false,
      shouldBeInComments: true,
    },
    {
      range: {
        startLineNumber: 3,
        startColumn: native2.indices![1][0] + 1,
        endLineNumber: 3,
        endColumn: native2.indices![1][1] + 1,
      },
      text: ' Section B',
      hasSeparatorLine: true,
      shouldBeInComments: true,
    },
  ])
  yes(true, '转换后的 findSectionHeaders 对 MARK 注释给出与原生 RegExp d 标志一致的行列范围')

  assert.throws(
    () => patchMonacoFindSectionHeaders('const markRegex = /MARK:/;'),
    /Failed to patch/,
    'patchMonacoFindSectionHeaders 对未匹配输入 fail-closed 抛错',
  )
  yes(true, 'patchMonacoFindSectionHeaders 对未知结构 fail-closed')

  const viteCfg = readRel('vite.config.ts')
  yes(
    viteCfg.includes('monacoChrome87CompatPlugin') && viteCfg.includes('monacoChrome87EsbuildPlugin'),
    'vite.config.ts 接入 monacoChrome87CompatPlugin 与 monacoChrome87EsbuildPlugin',
  )

  const plugin = monacoChrome87CompatPlugin()
  const transformed = plugin.transform(raw, '/tmp/node_modules/monaco-editor/esm/vs/editor/common/services/findSectionHeaders.js?v=12345')
  yes(
    transformed != null && !/\.indices\b/.test(transformed.code),
    'monacoChrome87CompatPlugin().transform 正确命中带 ?v= 查询参数的 findSectionHeaders.js',
  )
  yes(
    plugin.transform(raw, '/tmp/other.js') === null,
    'monacoChrome87CompatPlugin().transform 对非目标文件返回 null',
  )

  const tplEditor = readRel('src/components/workbench/TemplateEditor.vue')
  const varInput = readRel('src/components/workbench/VarInput.vue')
  yes(
    !/new\s+RegExp\(\s*['"]x['"]\s*,\s*['"]d['"]\s*\)/.test(tplEditor),
    "TemplateEditor.vue 不再在加载前用 new RegExp('x', 'd') 拦截 Monaco",
  )
  yes(
    !/new\s+RegExp\(\s*['"]x['"]\s*,\s*['"]d['"]\s*\)/.test(varInput),
    "VarInput.vue 不再在加载前用 new RegExp('x', 'd') 拦截 Monaco",
  )
}

assert.equal(fails, 0, `${fails} 条兼容性守卫失败`)
console.log(`\n全部 ${pass} 条兼容性断言通过`)
