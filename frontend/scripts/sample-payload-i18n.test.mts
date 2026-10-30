/**
 * 示例载荷的语言守卫（新建响应模板 / 一键插入片段 / AI 助手语言源）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/sample-payload-i18n.test.mts
 * 预期末行「全部通过（sample-payload-i18n：N 条断言）」，退出码 0。整组跑：npm test
 *
 * ## 为什么需要它（2026-10-30 用户实测截图）
 * 英文界面点「+ → Error body」新建响应模板，正文是
 *   { "code": 40001, "message": "参数错误" }
 * —— 示例载荷（插进用户模板里的假数据）跟着中文字面量走，英文用户会当成
 * i18n 漏翻。旧裁定「代码示例不翻译」（设计 §173）本意是别翻 JSON 键名 /
 * 指令 / 占位符，不是让**示例文案**永远说中文。
 *
 * ## 判据
 *   1) 行为：`stubTemplates(true)` 三件套都没有汉字；`stubTemplates(false)` 的
 *      error 正文**确实有**汉字（正样本：防止把中文也删光、两种语言都变英文）；
 *      两种语言的 JSON 都必须合法，且**结构一致**（只有 message 文案允许不同）。
 *   2) 行为：`pickSnippetBody` 四档都对，且**中文界面即使有 snippetEn 也取中文**
 *      （防止"英文变体存在就把中文顶掉"）；空白 snippetEn 按没写处理。
 *   3) 源码：用 `@vue/compiler-sfc` + TypeScript AST 读**活的**代码，不用正则 /
 *      `includes` —— 注释天然排除。2026-10-30 审计实测：用 `includes` 时，把真实
 *      调用改坏、再补一行同字符串注释，守卫仍全绿；把 `snippetEn` 整块注释掉，
 *      正则抽取器照样把它抽出来渲染，三层门禁全绿。
 *   4) 片段目录的正向不变量：中文正文**含汉字**的片段必须有 `snippetEn` ——
 *      只判「已有英文变体的那几条」会漏掉新加的中文片段（2026-10-30 审计 M1）。
 *
 * ⚠️ 本文件守不住什么：`snippetEn` 能不能被引擎渲染，由后端
 * `test_frontend_snippet_menu_english_variants_render` 真渲染把关 —— 前端没有引擎。
 * 两层合起来才闭合，任何一层删掉都留一个缺口。
 */
import { readFileSync } from 'node:fs'
import ts from 'typescript'
import { parse as parseSfc } from '@vue/compiler-sfc'
import { stubTemplates } from '../src/utils/stubTemplates.ts'
import { pickSnippetBody } from '../src/utils/snippetBody.ts'
import { uiLangFor } from '../src/utils/uiLang.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const read = (p: string) => readFileSync(new URL(`../src/${p}`, import.meta.url), 'utf8')
/** 与 `no-hardcoded-cjk.test.mts` 同一范围：Ext A（U+3400-4DBF）+ 基本区
 *  （U+4E00-9FFF）+ 兼容区（U+F900-FAFF）。用窄范围 `[一-鿿]` 会漏掉 `㐀`、`豈`
 *  这类汉字（2026-10-30 审计实测）。⚠️ 不含部首补充（U+2E80-2EFF）与 astral
 *  Ext B+（U+20000 以上）—— 那两类本项目从未出现；扩范围要同步 CJK 基线。 */
const CJK = /[㐀-䶿一-鿿豈-﫿]/

/* ---------- 解析工具：一律走真实解析器，不维护第二份词法器 ---------- */

function scriptOf(vuePath: string): { sf: ts.SourceFile; text: string } {
  const { descriptor, errors } = parseSfc(read(vuePath), { filename: vuePath })
  if (errors.length) throw new Error(`${vuePath} SFC 解析失败：${String(errors[0])}`)
  const text = descriptor.scriptSetup?.content ?? ''
  if (!text) throw new Error(`${vuePath} 没有 <script setup>`)
  return {
    sf: ts.createSourceFile(`${vuePath}.ts`, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS),
    text,
  }
}

/** 比较表达式时先把空白压平：`locale.value  ===  'en'` 与单空格视为同一形状 */
const norm = (s: string) => s.replace(/\s+/g, ' ').trim()

function calls(sf: ts.SourceFile, callee: string): ts.CallExpression[] {
  const out: ts.CallExpression[] = []
  const walk = (n: ts.Node): void => {
    if (ts.isCallExpression(n) && norm(n.expression.getText(sf)) === callee) out.push(n)
    ts.forEachChild(n, walk)
  }
  walk(sf)
  return out
}

function propsNamed(sf: ts.SourceFile, name: string): ts.Expression[] {
  const out: ts.Expression[] = []
  const walk = (n: ts.Node): void => {
    if (ts.isPropertyAssignment(n) && norm(n.name.getText(sf)) === name) out.push(n.initializer)
    ts.forEachChild(n, walk)
  }
  walk(sf)
  return out
}

function identifiers(sf: ts.SourceFile, name: string): ts.Identifier[] {
  const out: ts.Identifier[] = []
  const walk = (n: ts.Node): void => {
    if (ts.isIdentifier(n) && n.text === name) out.push(n)
    ts.forEachChild(n, walk)
  }
  walk(sf)
  return out
}

/** 对某个根标识符的成员调用名（`SNIPPETS.find` / `SNIPPETS.push` …） */
function memberCallsOn(sf: ts.SourceFile, root: string): string[] {
  const out: string[] = []
  const walk = (n: ts.Node): void => {
    if (ts.isCallExpression(n)) {
      const t = norm(n.expression.getText(sf))
      if (t.startsWith(`${root}.`)) out.push(t)
    }
    ts.forEachChild(n, walk)
  }
  walk(sf)
  return out
}

/** 把 `'a' + \`b\`` 这类**纯字面量**拼接摊平成真实文本；出现变量/函数调用则返回 null。
 *  TS AST 给的是 cooked 文本：`\n` 已是换行、`\${` 已是 `${` —— 与浏览器插入的一致。 */
function literalChain(e: ts.Expression): string | null {
  const parts: string[] = []
  const flat = (x: ts.Expression): boolean => {
    if (ts.isBinaryExpression(x) && x.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      return flat(x.left) && flat(x.right)
    }
    if (ts.isStringLiteral(x) || ts.isNoSubstitutionTemplateLiteral(x)) { parts.push(x.text); return true }
    return false
  }
  return flat(e) ? parts.join('') : null
}

interface LiveSnippet { key: string; snippet: string; snippetEn?: string }

/** 从 .vue 里读出**活着的**片段目录（注释掉的属性不会被 TS AST 看见） */
function liveSnippets(vuePath: string): LiveSnippet[] {
  const { sf } = scriptOf(vuePath)
  let arr: ts.ArrayLiteralExpression | null = null
  for (const stmt of sf.statements) {
    if (!ts.isVariableStatement(stmt)) continue
    for (const d of stmt.declarationList.declarations) {
      if (norm(d.name.getText(sf)) !== 'SNIPPETS') continue
      if (d.initializer && ts.isArrayLiteralExpression(d.initializer)) arr = d.initializer
    }
  }
  if (!arr) throw new Error(`${vuePath} 里找不到 SNIPPETS 数组字面量`)
  const propOf = (o: ts.ObjectLiteralExpression, name: string) =>
    o.properties.find(
      (p): p is ts.PropertyAssignment => ts.isPropertyAssignment(p) && norm(p.name.getText(sf)) === name,
    )
  return arr.elements.map((el, i) => {
    if (!ts.isObjectLiteralExpression(el)) throw new Error(`SNIPPETS[${i}] 不是对象字面量`)
    const keyNode = propOf(el, 'key')
    if (!keyNode || !ts.isStringLiteral(keyNode.initializer)) {
      throw new Error(`SNIPPETS[${i}].key 不是字符串字面量`)
    }
    const key = keyNode.initializer.text
    const snNode = propOf(el, 'snippet')
    const snippet = snNode ? literalChain(snNode.initializer) : null
    if (snippet === null) throw new Error(`SNIPPETS[${i}].snippet 不是纯字面量拼接 —— 抽取会漏内容`)
    const enNode = propOf(el, 'snippetEn')
    let snippetEn: string | undefined
    if (enNode) {
      const v = literalChain(enNode.initializer)
      if (v === null) throw new Error(`SNIPPETS[${i}].snippetEn 不是纯字面量拼接 —— 抽取会漏内容`)
      snippetEn = v
    }
    return { key, snippet, snippetEn }
  })
}

/** 载荷里所有**人类可读字符串**：JSON 先解析再取值（顺带解掉 \uXXXX 转义），
 *  非 JSON（XML / HTML）按原文判。 */
function payloadStrings(body: string): string[] {
  const head = body.trimStart()
  if (head.startsWith('{') || head.startsWith('[')) {
    try {
      const out: string[] = []
      const walk = (v: unknown): void => {
        if (typeof v === 'string') out.push(v)
        else if (Array.isArray(v)) v.forEach(walk)
        else if (v && typeof v === 'object') {
          // ⚠️ 键名也要判：中文 JSON 键（`"状态": 1`）后端按原文判会红、只扫值会绿
          // （2026-10-30 第二轮审计 ADV4）。两层口径要一致。
          for (const [k, val] of Object.entries(v as Record<string, unknown>)) { out.push(k); walk(val) }
        }
      }
      walk(JSON.parse(body))
      return out
    } catch { /* 不是合法 JSON：按原文判 */ }
  }
  return [body]
}
const hasCjk = (body: string) => payloadStrings(body).some((s) => CJK.test(s))

// ---- 1) 新建模板三件套 ----
console.log('== 1. 新建响应模板的示例载荷 ==')
const enTpl = stubTemplates(true)
const zhTpl = stubTemplates(false)

/** 把 message 的值抹平后序列化：两种语言**结构**必须一致，只有文案允许不同 */
const shape = (v: unknown): string =>
  JSON.stringify(v, (k, val) => (k === 'message' ? '<msg>' : val))

for (const kind of ['blank', 'page', 'error'] as const) {
  const en = enTpl[kind]
  const zh = zhTpl[kind]
  yes(!hasCjk(en.body), `★en:${kind} 正文没有汉字`, en.body.slice(0, 60))
  let enParsed: unknown = null
  let zhParsed: unknown = null
  try { enParsed = JSON.parse(en.body) } catch { /* 下面判 */ }
  try { zhParsed = JSON.parse(zh.body) } catch { /* 下面判 */ }
  // 正文必须是合法 JSON（模板注入坏了会静默存进库，用户保存后才发现）
  yes(enParsed !== null && typeof enParsed === 'object', `en:${kind} 是合法 JSON`)
  yes(zhParsed !== null && typeof zhParsed === 'object', `zh:${kind} 是合法 JSON`)
  // 结构对齐：只改英文那份、漏字段/多字段都会红
  yes(shape(enParsed) === shape(zhParsed), `${kind} 两语言结构一致（除 message 文案）`)
  yes(en.status_code === zh.status_code, `${kind} 两语言状态码一致`)
}

// ★正样本：中文界面确实给中文示例（否则"删光中文"也能过上面那组）
yes(hasCjk(zhTpl.error.body), '★zh:error 正文**有**汉字（正样本，防两种语言都变英文）')
yes(/参数错误/.test(zhTpl.error.body), 'zh:error 仍是「参数错误」（内容没被改坏）')
yes(/Invalid parameters/.test(enTpl.error.body), 'en:error 用英文示例文案')
yes(enTpl.error.status_code === 400, 'error 状态码 400')

// blank / page 两种语言应完全一致（它们的示例值本来就没有语言差异；
// 如果有人只改了英文那份，这里会红，提示两份在同一语义上漂移了）
yes(enTpl.blank.body === zhTpl.blank.body, 'blank 两种语言一致（示例值无语言差异）')
yes(enTpl.page.body === zhTpl.page.body, 'page 两种语言一致（示例值无语言差异）')

// ---- 2) 片段正文的语言选择 ----
console.log('== 2. 一键插入片段的选择逻辑 ==')
const both = { snippet: '中文载荷', snippetEn: 'English payload' }
const zhOnly = { snippet: '纯结构 ${uuid_v4()}' }
yes(pickSnippetBody(both, true) === 'English payload', '★en + 有 snippetEn → 英文')
yes(pickSnippetBody(both, false) === '中文载荷', '★zh + 有 snippetEn → **仍取中文**（英文变体不顶掉中文）')
yes(pickSnippetBody(zhOnly, true) === '纯结构 ${uuid_v4()}', 'en + 无 snippetEn → 回落原文（结构片段两种语言共用）')
// 空串 / 纯空白 snippetEn 视为「没写英文变体」→ 回落中文原文（若改成「有值就返回」，
// 用户会拿到空模板或一片空白，比拿到中文更糟）
yes(pickSnippetBody({ snippet: '中文载荷', snippetEn: '' }, true) === '中文载荷',
  'snippetEn 是空串 → 按没写处理，回落 snippet')
yes(pickSnippetBody({ snippet: '中文载荷', snippetEn: '   ' }, true) === '中文载荷',
  '★snippetEn 只有空白 → 也按没写处理（不会插出空白正文）')

// ---- 3) ApiDetailView 的接线（真实 TS AST，注释不算） ----
console.log('== 3. ApiDetailView 接线 ==')
let detail: { sf: ts.SourceFile; text: string }
try { detail = scriptOf('views/ApiDetailView.vue') } catch (e) {
  detail = null as unknown as { sf: ts.SourceFile; text: string }
  yes(false, 'ApiDetailView.vue 能解析出 <script setup>', String(e))
}
if (detail) {
  const st = calls(detail.sf, 'stubTemplates')
  yes(st.length === 1, 'ApiDetailView 里只有一处 stubTemplates(...) 调用', `实际 ${st.length} 处`)
  const arg0 = st[0]?.arguments[0]
  yes(!!arg0 && norm(arg0.getText(detail.sf)) === "locale.value === 'en'",
    '★onCreateExample 按当前语言取模板（活取值，不是常量）',
    arg0 ? norm(arg0.getText(detail.sf)) : '没有参数')
  yes(identifiers(detail.sf, 'STUB_TEMPLATES').length === 0,
    '没有残留的 STUB_TEMPLATES 常量（中文示例值已移出，防止有人改回写死的版本）')
  const imported = detail.sf.statements.some(
    (s) => ts.isImportDeclaration(s) && s.moduleSpecifier.getText(detail.sf).includes('@/utils/stubTemplates'),
  )
  yes(imported, '从 utils/stubTemplates 引入')
}

// ---- 4) SnippetMenu 接线 + 活的片段目录 ----
console.log('== 4. SnippetMenu 接线与片段目录 ==')
let menu: { sf: ts.SourceFile; text: string } | null = null
try { menu = scriptOf('components/workbench/SnippetMenu.vue') } catch (e) {
  yes(false, 'SnippetMenu.vue 能解析出 <script setup>', String(e))
}
if (menu) {
  const picks = calls(menu.sf, 'pickSnippetBody')
  yes(picks.length === 1, 'onPick 里只有一处 pickSnippetBody(...) 调用', `实际 ${picks.length} 处`)
  const langArg = picks[0]?.arguments[1]
  yes(!!langArg && norm(langArg.getText(menu.sf)) === "locale.value === 'en'",
    '★onPick 按**点击时**的语言取值（不是进 computed 时冻住）',
    langArg ? norm(langArg.getText(menu.sf)) : '没有第二个参数')
  const rawInsert = calls(menu.sf, 'emit').some((c) => {
    if (c.arguments.length !== 2) return false
    const a0 = norm(c.arguments[0].getText(menu.sf))
    const a1 = norm(c.arguments[1].getText(menu.sf))
    return (a0 === "'insert'" || a0 === '"insert"') && a1 === 's.snippet'
  })
  yes(!rawInsert, '没有残留「直接插 s.snippet」的老写法（改回去会让英文界面重陷中文载荷）')
  const imported = menu.sf.statements.some(
    (s) => ts.isImportDeclaration(s) && s.moduleSpecifier.getText(menu.sf).includes('@/utils/snippetBody'),
  )
  yes(imported, '显式 import 选择器')

  // ★ADV8（2026-10-30 第二轮审计）：`SNIPPETS` 留在 .vue、另建模块 `import` 后
  // `SNIPPETS.push(...EXTRA)` —— 前端只读数组字面量、后端只读 .vue，两层都假绿。
  // 所以这里把「对 SNIPPETS 的成员调用」限死为只读的 .find()。
  // 允许的只读调用：`.find()`（onPick 查片段）、`.map()`（items 计算标签）。
  // 其余一律可疑 —— push/splice/sort 会就地改目录，`SNIPPETS = SNIPPETS.concat(...)`
  // 由下面那条"不许整体重赋值"兜住。
  const READONLY_CALLS = new Set(['SNIPPETS.find', 'SNIPPETS.map'])
  const memberCalls = memberCallsOn(menu.sf, 'SNIPPETS')
  const illegal = memberCalls.filter((c) => !READONLY_CALLS.has(c))
  yes(illegal.length === 0,
    '★SNIPPETS 只被只读方法调用（find/map），没有 push/splice 之类的运行时追加',
    illegal.join(', '))
  const msf = menu.sf
  let reassigned = false
  const walkAssign = (n: ts.Node): void => {
    if (
      ts.isBinaryExpression(n) &&
      n.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      norm(n.left.getText(msf)) === 'SNIPPETS'
    ) reassigned = true
    ts.forEachChild(n, walkAssign)
  }
  walkAssign(msf)
  yes(!reassigned, 'SNIPPETS 没有被整体重新赋值')

  let catalog: LiveSnippet[] = []
  let catErr = ''
  try { catalog = liveSnippets('components/workbench/SnippetMenu.vue') } catch (e) {
    catErr = e instanceof Error ? e.message : String(e)
  }
  yes(!catErr, '能从 SNIPPETS 数组读出**活着的**片段（注释掉的属性不会被读到）', catErr)
  if (!catErr) {
    const withEn = catalog.filter((s) => (s.snippetEn ?? '').trim() !== '')
    // ★M1 正向不变量：中文正文含汉字 → 必须有英文变体
    const missing = catalog.filter((s) => hasCjk(s.snippet) && !withEn.some((x) => x.key === s.key))
    yes(missing.length === 0,
      '★中文正文含汉字却没有 snippetEn 的片段 = 0（新加中文载荷必须同时给英文）',
      missing.map((s) => s.key).join(', '))
    // ★反向：英文变体里不许再有汉字
    const badEn = withEn.filter((s) => hasCjk(s.snippetEn ?? ''))
    yes(badEn.length === 0, '★snippetEn 里没有汉字', badEn.map((s) => s.key).join(', '))
    // 显式清单：删一条 / 改名 / 加一条都会红（逼着同步后端渲染守卫）
    yes(JSON.stringify(withEn.map((s) => s.key).sort()) === JSON.stringify(['error', 'html_page']),
      '带英文变体的片段清单 = {error, html_page}',
      withEn.map((s) => s.key).join(', '))
    // 正样本：中文正文里确实有含汉字的片段（防止"两边都删光"也能过 M1）
    const zhCjk = catalog.filter((s) => hasCjk(s.snippet)).map((s) => s.key).sort()
    yes(zhCjk.length >= 2, '★中文正文里确有含汉字的片段（正样本，防两边都删光）', zhCjk.join(', '))
  }
}

// ---- 5) AI 助手的语言源 ----
console.log('== 5. AI 助手的 ui_lang ==')
let drawer: { sf: ts.SourceFile; text: string } | null = null
try { drawer = scriptOf('components/workbench/AiAssistDrawer.vue') } catch (e) {
  yes(false, 'AiAssistDrawer.vue 能解析出 <script setup>', String(e))
}
if (drawer) {
  const vals = propsNamed(drawer.sf, 'ui_lang').map((v) => norm(v.getText(drawer.sf)))
  yes(vals.length >= 1, 'AiAssistDrawer 里能找到 ui_lang 字段', `实际 ${vals.length} 处`)
  // ★行为：后端提示词只认 `ui_lang == "zh"`，'zh-CN' 会被判成**英文**
  // （2026-10-30 第二轮审计实测：`ui_lang: locale.value` 时守卫全绿但中文界面拿到英文）
  yes(uiLangFor('zh-CN') === 'zh', '★uiLangFor(zh-CN) = zh（不能把 locale 标签直接发后端）')
  yes(uiLangFor('en') === 'en', '★uiLangFor(en) = en')
  yes(uiLangFor('en-US') === 'en', 'uiLangFor(en-US) = en（前缀判断，加语言不用改这里）')
  yes(uiLangFor('') === 'zh', 'uiLangFor(空串) = zh（兜底中文）')
  // ★接线：必须走归一化函数 —— 只断言"包含 locale.value"时，`ui_lang: locale.value`
  // 能骗过（审计 ADV1），而那正是会出错的写法。
  yes(vals.every((v) => /^uiLangFor\(locale\.value\)$/.test(v)),
    '★ui_lang = uiLangFor(locale.value)（不是 locale.value 原样、不是 navigator）', vals.join(' | '))
  yes(vals.every((v) => !v.includes('navigator')),
    'ui_lang 不取自浏览器语言（浏览器语言 ≠ 界面语言）', vals.join(' | '))
  const importedLang = drawer.sf.statements.some(
    (s) => ts.isImportDeclaration(s) && s.moduleSpecifier.getText(drawer.sf).includes('@/utils/uiLang'),
  )
  yes(importedLang, '显式 import uiLangFor')
}

console.log(`\n${fails === 0 ? '全部通过' : '有失败'}（sample-payload-i18n：${pass + fails} 条断言，${pass} 通过 / ${fails} 失败）`)
process.exit(fails === 0 ? 0 : 1)
