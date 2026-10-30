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

/** 读普通 .ts 源文件（非 SFC） */
function tsSource(path: string): { sf: ts.SourceFile; text: string } {
  const text = read(path)
  return {
    sf: ts.createSourceFile(`${path}.ts`, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS),
    text,
  }
}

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

// ---- 6) 导入请求的语言（D21）----
// 英文界面导入项目 / OpenAPI 时，包里没写名字的响应模板会落库成「默认响应」。
// 后端已收 locale（ImportRequest.locale），前端必须按**界面语言**填 ——
// navigator.language 可以 ≠ 界面语言（用户手动切过语言）。
console.log('== 6. 导入请求的 locale ==')
{
  const { sf } = tsSource('api/port.ts')

  /** 某个导入函数里 `api.post(url, {...})` 的载荷对象 */
  function payloadOf(fnName: string): ts.ObjectLiteralExpression | null {
    const fn = sf.statements.find(
      (s): s is ts.FunctionDeclaration => ts.isFunctionDeclaration(s) && s.name?.text === fnName,
    )
    if (!fn?.body) return null
    const objs: ts.ObjectLiteralExpression[] = []
    const walk = (n: ts.Node): void => {
      if (ts.isCallExpression(n) && norm(n.expression.getText(sf)) === 'api.post') {
        const a = n.arguments[1]
        if (a && ts.isObjectLiteralExpression(a)) objs.push(a)
      }
      ts.forEachChild(n, walk)
    }
    walk(fn.body)
    return objs.length === 1 ? objs[0] : null
  }

  /** 载荷里 locale 属性的值表达式（压平后）；没有则 null */
  function localeValue(fnName: string): string | null {
    const obj = payloadOf(fnName)
    if (!obj) return null
    const prop = obj.properties.find(
      (p): p is ts.PropertyAssignment => ts.isPropertyAssignment(p) && norm(p.name.getText(sf)) === 'locale',
    )
    return prop ? norm(prop.initializer.getText(sf)) : null
  }

  const expect = 'uiLangFor(currentLocaleTag())'
  for (const fnName of ['importProject', 'importOpenApi']) {
    const v = localeValue(fnName)
    yes(v === expect, `★${fnName} 的载荷带界面语言 locale`, `实际：${v ?? '（没有）'}`)
    yes(v !== null && !v.includes('navigator'), `${fnName} 不取自浏览器语言`, `实际：${v ?? ''}`)
  }
  // 正/反样本：全文件恰好两处 locale 属性（预览是只读、不产生默认名，不该带）
  const localeProps = propsNamed(sf, 'locale').length
  yes(localeProps === 2, 'locale 属性恰好两处（两个导入入口；预览不带）', `实际 ${localeProps} 处`)
  const imports = sf.statements
    .filter((s): s is ts.ImportDeclaration => ts.isImportDeclaration(s))
    .map((s) => s.moduleSpecifier.getText(sf))
  yes(imports.includes("'@/locales'"), '从 @/locales 取 currentLocaleTag')
  yes(imports.includes("'@/utils/uiLang'"), '从 @/utils/uiLang 取 uiLangFor（归一化，不发 zh-CN）')
}

// ---- 7) 新建项目的默认假数据语言（D22）----
// 英文界面新建项目后 faker.name() 仍产中文姓名。修法是新建入口按**界面语言**
// 注入 faker_locale。两段表达式都从源码取出后真跑（不是抄一份逻辑再断言）：
//   1) defaultFakerLocale() 的 return 表达式；
//   2) createProject 的请求载荷对象（顺带验证 spread 顺序：显式值优先）。
console.log('== 7. 新建项目的 faker_locale ==')
{
  const { sf } = tsSource('api/projects.ts')
  const fnNamed = (name: string) =>
    sf.statements.find(
      (s): s is ts.FunctionDeclaration => ts.isFunctionDeclaration(s) && s.name?.text === name,
    )
  // ★同名顶层函数唯一（第三轮审计）：在文件末尾追加一个硬编码的
  // `createProject`，`find` 仍取第一个，守卫 66/0 全绿。
  const declCount = (name: string) =>
    sf.statements.filter(
      (s) => ts.isFunctionDeclaration(s) && s.name?.text === name,
    ).length
  yes(declCount('defaultFakerLocale') === 1, '★defaultFakerLocale 顶层定义唯一（防同名诱饵）')
  yes(declCount('createProject') === 1, '★createProject 顶层定义唯一（防同名诱饵）')

  // ★收集函数体内**所有** return（含 if/try/switch 里的）：只取第一个
  // return 时，`if (true) return 'en'` 这类提前短路完全隐形（第四轮审计）。
  const collectReturns = (n: ts.Node, out: ts.ReturnStatement[] = []): ts.ReturnStatement[] => {
    if (ts.isReturnStatement(n)) out.push(n)
    // 回调必须返回 undefined：ts.forEachChild 把真值当「提前结束」，
    // `(c) => collectReturns(c, out)` 返回数组（真值）→ 每个节点只走第一个
    // 子节点，try/finally 里的第二个 return 静默漏计（第五轮审计实测）。
    ts.forEachChild(n, (c) => {
      collectReturns(c, out)
    })
    return out
  }
  // ★收集器自证（第五轮审计）：喂一段 try/finally 双 return，必须数到 2。
  // 上面那行回退成无花括号写法时这里红「实际 1 个」，而真实源码守卫仍绿 ——
  // 自证比真实源码更早暴露收集器本身的退化。
  {
    const probe = ts.createSourceFile(
      'collect-returns-probe.ts',
      'function f() { try { return 1 } finally { return 2 } }',
      ts.ScriptTarget.Latest,
      true,
    )
    const probeFn = probe.statements.find(ts.isFunctionDeclaration)
    const probeReturns = probeFn?.body ? collectReturns(probeFn.body) : []
    yes(
      probeReturns.length === 2,
      '★collectReturns 能数到 try/finally 里的两个 return（收集器自证）',
      `实际 ${probeReturns.length} 个`,
    )
  }
  const langBody = fnNamed('defaultFakerLocale')?.body
  const langReturns = langBody ? collectReturns(langBody) : []
  yes(langReturns.length === 1, '★defaultFakerLocale 只有一个 return（防提前 return 短路）', `实际 ${langReturns.length} 个`)
  const ret = langReturns[0]
  const retExpr = ret?.expression ? norm(ret.expression.getText(sf)) : null
  if (retExpr) {
    // eslint-disable-next-line no-new-func -- 求值的是本仓库源码里的纯表达式
    const run = new Function('uiLangFor', 'currentLocaleTag', `return (${retExpr})`) as
      (f: (x: string) => string, g: () => string) => string
    yes(run(uiLangFor, () => 'en') === 'en', "★英文界面的默认 faker_locale = 'en'（中性英语，不是 en_US）")
    yes(run(uiLangFor, () => 'zh-CN') === 'zh_CN', '中文界面的默认 faker_locale = zh_CN')
    // ★带地区的英文标签（en-US / en-GB）：直接比 `=== 'en'` 的实现会落到
    // zh_CN，只有走 uiLangFor 前缀归一化才对（2026-10-31 审计 P3）。
    yes(run(uiLangFor, () => 'en-US') === 'en', '★en-US 也归一到 en（必须经 uiLangFor）')
  } else {
    yes(false, 'defaultFakerLocale 里有 return 表达式')
  }

  const objs: ts.ObjectLiteralExpression[] = []
  const createFn = fnNamed('createProject')
  const createReturns = createFn?.body ? collectReturns(createFn.body) : []
  yes(createReturns.length === 1, '★createProject 只有一个 return（防提前 return 短路）', `实际 ${createReturns.length} 个`)
  const retCall = createReturns[0]?.expression
  yes(
    !!retCall &&
      ts.isCallExpression(retCall) &&
      norm(retCall.expression.getText(sf)) === 'api.post',
    '★createProject 的 return 直接是 api.post(...)（防提前 return 假实现）',
  )
  if (createFn?.body) {
    const walk = (n: ts.Node): void => {
      if (ts.isCallExpression(n) && norm(n.expression.getText(sf)) === 'api.post') {
        const a = n.arguments[1]
        if (a && ts.isObjectLiteralExpression(a)) objs.push(a)
      }
      ts.forEachChild(n, walk)
    }
    walk(createFn.body)
  }
  yes(objs.length === 1, 'createProject 只有一处 api.post 载荷', `实际 ${objs.length} 处`)
  if (objs.length === 1) {
    const objText = norm(objs[0].getText(sf))
    // eslint-disable-next-line no-new-func
    const make = new Function('defaultFakerLocale', 'payload', `return (${objText})`) as
      (d: () => string, p: Record<string, unknown>) => Record<string, unknown>
    yes(make(() => 'en', { name: 'x' }).faker_locale === 'en', '创建载荷带 faker_locale 默认值')
    // ★中文界面同样要跟默认函数走：只传 en 时，调用点写死 'en' 也全绿
    // （第三轮审计：把兜底改成字面量 'en'，守卫 66/0 通过）。
    yes(make(() => 'zh_CN', { name: 'x' }).faker_locale === 'zh_CN', '★中文界面默认 zh_CN（防调用点写死 en）')
    yes(
      make(() => 'en', { name: 'x', faker_locale: 'ja_JP' }).faker_locale === 'ja_JP',
      '★显式 faker_locale 覆盖默认值',
    )
    // ★调用方字段必须原样保留：只断言 faker_locale 时，删掉 `...payload`
    // 守卫仍绿，而 createProject 会只发 faker_locale（后端 422 缺 code）。
    yes(
      make(() => 'en', { code: 'c1', name: 'x', description: 'd' }).code === 'c1' &&
        make(() => 'en', { code: 'c1', name: 'x', description: 'd' }).description === 'd',
      '★payload 的其它字段仍被 spread 进载荷（删掉 ...payload / 只挑 code+name 都要红）',
    )
    // ★对象 spread 会连显式 undefined / null 一起覆盖进来；兜底必须放在
    // spread 之后，否则「表单整体 spread」时默认值会被静默打掉。
    yes(
      make(() => 'en', { name: 'x', faker_locale: undefined }).faker_locale === 'en',
      '★显式 undefined 不打掉默认值（`||` 兜底）',
    )
    yes(
      make(() => 'en', { name: 'x', faker_locale: null }).faker_locale === 'en',
      '显式 null 回落默认值',
    )
    // ★空串来自表单占位值，合法 locale 一定是非空字符串：必须回落默认，
    // 而不是原样发给后端换 422（`??` 与 `||` 的差别，2026-10-31 审计 P3）。
    yes(
      make(() => 'en', { name: 'x', faker_locale: '' }).faker_locale === 'en',
      '★空串回落默认值（`||` 而非 `??`）',
    )
    // ★纯空白也是「没选」：`||` 只认 falsy，'  ' 是 truthy（第三轮审计）。
    yes(
      make(() => 'en', { name: 'x', faker_locale: '   ' }).faker_locale === 'en',
      '★纯空白回落默认值（trim）',
    )
    // ★运行时非字符串：42.trim() 会抛 TypeError，`String(...)` 包一层后
    // 变成 '42' 交给后端（路由级校验回 400，不是 422：'42' 满足
    // min_length=2，第六轮审计 P3-3 更正）。回退成 `(payload.faker_locale || '')`
    // 时这里抛错，而其余断言全绿 —— 自证只对 `String` 这一层敏感（第五轮审计）。
    yes(
      make(() => 'en', { name: 'x', faker_locale: 42 }).faker_locale === '42',
      '★非字符串 locale 转成字符串（String 兜底）',
    )
  }
}

console.log(`\n${fails === 0 ? '全部通过' : '有失败'}（sample-payload-i18n：${pass + fails} 条断言，${pass} 通过 / ${fails} 失败）`)
process.exit(fails === 0 ? 0 : 1)
