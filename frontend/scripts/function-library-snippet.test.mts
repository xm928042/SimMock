/**
 * 函数库卡片「snippet 不给按钮」的守卫（跨语言契约的前端执行者）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/function-library-snippet.test.mts
 * 预期末行「全部通过（function-library-snippet：N 条断言）」，退出码 0。整组跑：npm test
 *
 * ⚠️ 2026-10-14 订正：本节原写「`&&` 链在第 13 段 `asset-library-edit.test.mts`
 * 处短路、本脚本从未被执行、连带 8 个守卫在 CI 里都是死的」。**实测该说法已不成立**：
 * 段 13 现在是 `try-request-card.test.mts`；`asset-library-edit.test.mts` 单跑 200/200 绿；
 * `npm test` 退出码 0 且**最后一段**（`user-manual-markdown.test.mts`）确实执行到了 ——
 * 链尾跑到了，说明中间没有短路。原说法记的是更早那版 `&&` 链的状态，保留订正痕迹以免
 * 下一个读者又被它劝退。（`&&` 链「一处红则后面全不跑」这个**结构性**弱点仍在，
 * 改 `;` 会把退出码变成只看最后一段、真实失败被吞，故仍不动。）
 *
 * ============================ 断言清单（7 组）================================
 *   0) 前提：SFC 能解析、模板能编译、`isSnippet` 能从真源码里求值（4）
 *   1) `isSnippet` 的判据语义（★跑的是**真实现**，16）
 *   2) 逐卡片真渲染：snippet 零按钮 / expr 与缺 kind 各两个（★承重段，51）
 *   3) snippet 卡片的展示形态：灰标 + <pre>（9）
 *   4) 按钮真的能点，且调的是本卡 example 的 onTry / onInsert（14）
 *   5) 跨语言不变式：后端 directive 逐条带 kind=snippet、context 逐条带 kind=expr（10）
 *   6) description 的 markdown 渲染（★用户看得见的那层；真语料 61 条 + 真模板接线，12）
 *
 * 以上条数为 2026-10-14 逐组实测（合计 116）。**0/1/2/4 组原写 5/10/33/10 是早期
 * 版本的数**，早已漂开 —— 加组 6 时一并订正。改断言时请重数这一块（数法见
 * `node … | awk '/^== /{…}'`，README「计数表」一节同款教训）。
 *
 * ## 为什么必须有一条这样的守卫
 * 后端三轮下来，「snippet 隐藏按钮」这件事**只有注释约定、没有任何测试守得住**：
 * `manual.py` 把同一份声明在四处独立复述（改 2 处漏第 3 点的返工就是这么来的），
 * 而按钮渲染在前端 —— 后端测试**碰不到**那段模板。本文件是该契约的唯一执行者。
 * （`manual.py` 里那批注释已在本次一并退休，理由挪到了 `FunctionLibrary.vue` 旁。）
 *
 * ## 为什么是「真渲染」而不是读源码文本
 * 仓里没有 jsdom / @vue/test-utils，但**这里不需要**：要守的是一段**纯展示模板**，
 * 它不碰网络、不碰 store、不碰生命周期。所以做法是
 *   1. `vue/compiler-sfc`（vue 包自己的公开子路径，不新增依赖）解出真 `<template>`；
 *   2. `compileTemplate` 把它编成真 render 函数；
 *   3. 组 2/3 用真 `vue/server-renderer` 渲染成 HTML 再按卡片切段断言；
 *      组 4 直接遍历 render 产出的 vnode 树、**真的调用按钮的 onClick**。
 * 判据因此是**渲染结果与运行行为**，不是字符串匹配：把 `v-if` 去掉（snippet 卡片
 * 也渲染出两个按钮）会真的多出一段 HTML，组 2 立刻红。
 *
 * ⚠️ 本文件守不住什么（写明是为了别把它当成行为验证的全体）：
 *   - 样式像素（`.fn-badge` / `.fn-eg-multi` 只断「有定义」，效果靠浏览器实测）；
 *   - 抽屉的真实交互（开合动画、teleport、el-tabs 的懒渲染与切换）；
 *   - 「试运行」点下去之后 `/template/try` 的真实响应 —— 那在后端侧测。
 *   运行时兜底仍是 `npm run vue-tsc` + 浏览器实测。
 *
 * ## 变异验证
 * 环境变量 `FN_LIBRARY_SRC` 可把被测 `.vue` 指到**仓库外**的改坏副本（见 README
 * 「变异验证」一节），因此不必动工作区就能确认本守卫确实会红。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { stripTypeScriptTypes } from 'node:module'

import { compileTemplate, parse } from 'vue/compiler-sfc'

import { renderInlineMarkdown } from '../src/utils/markdown.ts'
import { fnDescriptionOf, fnNameOf, fnSignatureOf, localizedText } from '../src/utils/fnText.ts'
import * as Vue from 'vue'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
/* ⚠️ 2026-10-30（i18n 迁移）：FunctionLibrary.vue 现在走 `useI18n()` 与 `<i18n-t>`，
 * 没装插件的 SSR app 会 `_ctx.t is not a function`，`<i18n-t>` 也解析不出来 ——
 * 组 6 的标题/渲染断言会先在模板期抛错。语言**钉死 zh-CN**：本节断言的基准文本
 * （「时间」「函数」与中文 description）就是按中文目录写的。 */
import { i18n } from '../src/locales/index.ts'
i18n.global.locale.value = 'zh-CN'

let fails = 0
let pass = 0
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else { pass++; console.log(`✓ ${label}`) }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function ge(actual: number, min: number, label: string) {
  if (actual >= min) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}\n    实际 ${actual} < ${min}`); fails++ }
}

const VUE = process.env.FN_LIBRARY_SRC
  ?? 'frontend/src/components/workbench/FunctionLibrary.vue'
const MANUAL = process.env.FN_MANUAL_PY ?? 'backend/app/template/manual.py'
/** 路径一律**相对仓库根**（本脚本要读 backend/ 下的文件，故不能用 scripts 的 URL 基准）。 */
const ROOT = fileURLToPath(new URL('../../', import.meta.url))
const read = (rel: string): string => readFileSync(resolve(ROOT, rel), 'utf8')

/** 函数库条目。`kind` 刻意**可选** —— 407 条里只有 22 条带它（context 14 + directive 8）。 */
interface Fn {
  name: string
  category: string
  description: string
  example: string
  kind?: 'expr' | 'snippet'
}

/* ===========================================================================
 * 0) 前提
 * ========================================================================= */
console.log('\n== 0) 前提 ==')

const sfcSrc = read(VUE)
const { descriptor, errors: sfcErrors } = parse(sfcSrc, { filename: VUE })
yes(sfcErrors.length === 0, `0.1 ${VUE} 能被解析（SFC 无语法错）`)
yes(!!descriptor.template, '0.2 有 <template> 段')
yes(!!descriptor.scriptSetup, '0.3 有 <script setup> 段')

/**
 * 从**真源码**里抠出 `isSnippet` 再求值 —— 不在本文件里重抄一份。
 * 重抄的副本恒真：把产品代码改坏它照样全绿（asset-library 那次复审就是抓到
 * 12 条自测断言在实现改坏后仍然全部通过）。抠不出来 / 求值失败必须红。
 */
const scriptSrc = descriptor.scriptSetup?.content ?? ''
const snippetFnSrc =
  /(?:export\s+)?function\s+isSnippet\s*\([^)]*\)[^{]*\{[\s\S]*?\n\}/.exec(scriptSrc)?.[0]
let isSnippet: (fn: Fn) => boolean = () => false
let snippetEvalOk = false
if (snippetFnSrc) {
  try {
    const js = stripTypeScriptTypes(snippetFnSrc, { mode: 'strip' })
    isSnippet = new Function(`${js}\nreturn isSnippet`)() as (fn: Fn) => boolean
    snippetEvalOk = typeof isSnippet === 'function'
  } catch (e) {
    console.error(`    isSnippet 求值失败：${(e as Error).message}`)
  }
}
yes(snippetEvalOk, '0.4 能从真源码里抠出并求值 isSnippet（抠不出就红，不许静默跳过）')

/* ===========================================================================
 * 1) `isSnippet` 的判据语义
 * ---------------------------------------------------------------------------
 * 承重的是「`kind` 缺失 ⇒ false」：后端 407 条里只有 22 条带 `kind`，另外 385 条
 * 没有这个键 —— 其中 346 条由 faker_doc.py 批量生成（288 方法 + 58 语言），
 * 另 39 条是手写在 manual.py 里的（不是「只有 faker 分类缺 kind」）。判据一旦写成
 * `kind !== 'expr'` 或 `!fn.kind`，**整个函数库会集体失去两个按钮**，而没有任何后端
 * 测试会红 —— 后端不渲染模板。
 * ========================================================================= */
console.log('\n== 1) isSnippet 的判据语义 ==')
if (snippetEvalOk) {
  const f = (kind?: unknown): Fn =>
    ({ name: 'n', category: 'c', description: '', example: '', ...(kind === undefined ? {} : { kind }) })
  eq(isSnippet(f('snippet')), true, '1.1 kind=snippet ⇒ true（控制指令不给按钮）')
  eq(isSnippet(f('expr')), false, '1.2 kind=expr ⇒ false（上下文变量照常给按钮）')
  eq(isSnippet(f()), false, '★1.3 kind 缺失 ⇒ false（385 条存量条目的真实形状）')
  eq(isSnippet({ name: 'n', category: 'c', description: '', example: '', kind: undefined }), false,
     '1.4 kind 显式 undefined ⇒ false')
  eq(isSnippet(f(null)), false, '1.5 kind=null ⇒ false（脏数据不当 snippet）')
  eq(isSnippet(f('Snippet')), false, '1.6 kind 大小写不符 ⇒ false（只认全小写字面量）')
  eq(isSnippet(f('unknown')), false, '1.7 kind 未知取值 ⇒ false（不按「非 expr 即 snippet」猜）')
  eq(isSnippet(f('')), false, '1.8 kind 空串 ⇒ false')
  // 反向自证：这两条若恒真，上面 7 条全是摆设
  yes(isSnippet(f('snippet')), '（对照）确实存在使 isSnippet 为 true 的输入')
  yes(!isSnippet(f('expr')), '（对照）确实存在使 isSnippet 为 false 的输入')
  ge(scriptSrc.length, 1, '（前提）script 源码非空')
}

/* ===========================================================================
 * 语料：8 snippet + 3 expr + 3 缺 kind（形状照抄后端真实条目）
 * ========================================================================= */
const SNIPPETS: Fn[] = [
  { name: '$set', category: 'directive', kind: 'snippet', description: 'd', example: '{"$set": {"n": "1"}}' },
  { name: '$if', category: 'directive', kind: 'snippet', description: 'd', example: '{"$if": "a", "$then": {}}' },
  { name: '$switch', category: 'directive', kind: 'snippet', description: 'd', example: '{"$switch": []}' },
  { name: '$raw', category: 'directive', kind: 'snippet', description: 'd', example: '{"$raw": 1}' },
  { name: '${repeat(n)}', category: 'directive', kind: 'snippet', description: 'd', example: '{"a": "${repeat(3)}"}' },
  { name: "${repeat(arr, as='x')}", category: 'directive', kind: 'snippet', description: 'd', example: '{"a": "${repeat(arr)}"}' },
  { name: '${repeat(arr)}', category: 'directive', kind: 'snippet', description: 'd', example: '{"a": "${repeat(arr)}"}' },
  { name: '$${ 转义', category: 'directive', kind: 'snippet', description: 'd', example: '"$${literal}"' },
]
const EXPRS: Fn[] = [
  { name: 'request.query', category: 'context', kind: 'expr', description: 'd', example: "${default(request.query.plan, 'N/A')}" },
  { name: 'request.method', category: 'context', kind: 'expr', description: 'd', example: '${request.method}' },
  { name: 'path.x', category: 'context', kind: 'expr', description: 'd', example: "${default(path.id, '')}" },
]
/**
 * 缺 `kind` 的存量条目：407−22 = 385 条就是这个形状。
 *
 * ⚠️ 别把这 385 条当成「faker 那一批」—— 缺 kind 有两个来源，语料两类都覆盖了：
 *   - 手写在 manual.py 的（random 7 / time 6 / encode 11 / http 3 / id 4 / utils 8）：
 *     `random_int`、`now_iso` 是这一类；
 *   - faker_doc.py 批量生成的（288 方法 + 58 语言）：`faker.name` 是这一类。
 * 这份语料是组 2 全部「对照组」的输入，上面两行注释写错分类就会让对照失去意义。
 */
const NO_KIND: Fn[] = [
  { name: 'random_int', category: 'random', description: 'd', example: '${random_int(1, 100)}' },
  { name: 'faker.name', category: 'faker', description: 'd', example: '${faker.name}' },
  { name: 'now_iso', category: 'time', description: 'd', example: '${now_iso()}' },
]
const PLAIN = [...EXPRS, ...NO_KIND]
const ALL_FNS = [...SNIPPETS, ...EXPRS, ...NO_KIND]
const CATEGORIES = [
  { key: 'directive', label: '控制指令' },
  { key: 'context', label: '上下文变量' },
  { key: 'random', label: '随机' },
  { key: 'faker', label: '假数据' },
  { key: 'time', label: '时间' },
]

/* ===========================================================================
 * 2/3) 渲染器：真模板编译 + 真 SSR 渲染
 * ========================================================================= */
let render: ((ctx: Record<string, unknown>) => unknown) | null = null
{
  const compiled = compileTemplate({
    source: descriptor.template!.content,
    id: 'function-library-guard',
    filename: VUE,
  })
  yes(compiled.errors.length === 0, '2.0（前提）模板能编译')

  // 把 `import { a as b, c as d } from "vue"` + `export function render`
  // 改写成 `const { a: b, c: d } = Vue` + `function render`，好让整段能
  // 在 `new Function('Vue', …)` 里求值（不落临时文件、不污染工作区）。
  // ⚠️ import 子句里是 ES 的 `as` 重命名，**解构赋值里必须写成 `:`** —— 直接把
  //   `import … from "vue"` 换成 `const {…} = Vue` 会生成 `{a as b}` 这种非法解构，
  //   求值时抛 `Unexpected identifier 'as'`（本脚本第一版就踩了这个）。
  // ⚠️ 替换没发生时 new Function 会拿到一个不含 render 的作用域，后续判据会以
  //   「渲染出空串」的形式红，但报错指向错误的地方 —— 所以先断一次（2.0b）。
  const importLine = /^import\s+\{([^}]*)\}\s+from\s+"vue"$/m.exec(compiled.code)
  yes(importLine !== null, '2.0b-1（前提）编译产物里找得到 vue 的 import 子句')
  const bindings = (importLine?.[1] ?? '').split(',')
    .map((s) => s.trim()).filter(Boolean)
    .map((s) => s.replace(/\s+as\s+/, ': ')).join(', ')
  const code = compiled.code
    .replace(/^import\s+\{[^}]*\}\s+from\s+"vue"$/m, `const { ${bindings} } = Vue`)
    .replace(/^export function render\b/m, 'function render')
  yes(code.startsWith('const {') && /\nfunction render\s*\(/.test(code),
     '2.0b-2（前提）编译产物已改写成可直接求值的形式')
  try {
    render = new Function('Vue', `${code}\nreturn render`)(Vue) as never
  } catch (e) {
    console.error(`    render 求值失败：${(e as Error).message}`)
  }
  yes(typeof render === 'function', '2.0c（前提）render 函数已拿到')
}
// ⚠️ 后面 2/3/4 组全都建立在「渲染成功」之上。渲染失败时它们会拿到**空卡片集**，
//   而「0 张卡片满足任意性质」在 `eq(0, 0)` 下是绿的 —— 整组自证。所以把这条
//   前提单独断出来：渲染失败 → 这里就红，后面不必再看。
yes(render !== null, '2.0d（前提）渲染器就绪，否则组 2/3/4 会整体空跑变绿')

/**
 * 渲染期登记的按钮（组 4 断言用）。
 *
 * 为什么不遍历 vnode 树自己找按钮：编译产物里 `el-button` 出现在
 * `el-tab-pane` 的 default slot 里，而 slot 是 `_withCtx(() => [...])` **函数**
 * —— 不执行它就拿不到里面的 vnode，执行它又需要渲染上下文。改成让 stub 在
 * **自己的 setup 里登记一次**（SSR 下每个实例恰好 setup 一次），既绕开这层，
 * 又仍然是「真实渲染出来的那个按钮的处理器」，不是猜出来的。
 */
const REGISTERED: { label: string; handler: (e?: unknown) => void }[] = []

/** el-button 的 stub：登记模板传进来的 onClick（点击时转调它）。 */
const ButtonStub = {
  name: 'StubElButton',
  inheritAttrs: false,
  props: ['onClick'],
  setup(props: { onClick?: (e?: unknown) => void }, { slots }: { slots: Record<string, any> }) {
    const label = (): string => String(slots.default?.()[0]?.children ?? '')
    REGISTERED.push({ label: label(), handler: (e?: unknown) => props.onClick?.(e) })
    return () => h('button', { 'data-btn': 'el-button' }, slots.default?.())
  },
}
const STUBS: Record<string, unknown> = {
  'el-drawer': { name: 'el-drawer', setup: (_: unknown, { slots }: any) => () => h('div', slots.default?.()) },
  'el-tabs': { name: 'el-tabs', setup: (_: unknown, { slots }: any) => () => h('div', slots.default?.()) },
  'el-tab-pane': { name: 'el-tab-pane', setup: (_: unknown, { slots }: any) => () => h('div', slots.default?.()) },
  'el-input': { name: 'el-input', setup: () => () => h('div') },
  'el-divider': { name: 'el-divider', setup: () => () => h('hr') },
  'el-alert': { name: 'el-alert', setup: (_: unknown, { slots }: any) => () => h('div', slots.default?.()) },
  'el-tag': { name: 'el-tag', setup: (_: unknown, { slots }: any) => () => h('span', slots.default?.()) },
  'body-preview-box': { name: 'body-preview-box', setup: () => () => h('div') },
  'el-button': ButtonStub,
}

/** 传给真 render 的作用域。onTry/onInsert 收上来的参数落到 CLICKED。 */
const seen: { try: string[]; insert: string[] } = { try: [], insert: [] }
const ctx = {
  open: true,
  keyword: '',
  loading: false,
  activeCat: 'directive',
  expr: '',
  running: false,
  result: null,
  categories: CATEGORIES,
  functions: ALL_FNS,
  functionsOf: (cat: string) => ALL_FNS.filter((f) => f.category === cat),
  totalOf: (cat: string) => ALL_FNS.filter((f) => f.category === cat).length,
  isSnippet,
  /* i18n 迁移（2026-10-30）后模板读 `t(...)` 与 `catLabel(...)`。真组件里它们来自
   * `useI18n()` / 同文件函数；这里 ctx 是脚本绑定的人造替身，必须补上同名项，
   * 否则模板期就抛 `_ctx.t is not a function`，整组断言以「空卡片集」假绿。
   *
   * `t` 用**真全局 composer**而不是手写桩：文案键打错 / 复数档选错时，渲染结果
   * 会是键名或错误档位，判据就红 —— 假桩会让这类错误静默通过。语言已在文件头
   * 钉死 zh-CN，本节的基准文本（「控制指令」「函数」等）都按中文目录写。
   * `catLabel` 复用**真** `localizedText`（与组件同一条回落判据）。 */
  t: (key: string, named?: Record<string, unknown>) =>
    (i18n.global as unknown as { t: (k: string, n?: unknown) => string }).t(key, named ?? {}),
  catLabel: (cat: { label: string; label_en?: string }) => localizedText(cat.label, cat.label_en),
  /* 说明行现在走 `fnDescriptionOf`（按语言二选一，真实现）。语料里的
   * `description` 都是中文，zh-CN 下原样返回 —— 组 6 的 markdown 断言不变。 */
  fnDescriptionOf,
  /* 名称/签名同理（2026-10-30 截图 #18）：模板读 `fnNameOf(fn)` / `fnSignatureOf(fn)`，
   * 也用**真实现** —— 语料里中文条目与英文半都要能取到。 */
  fnNameOf,
  fnSignatureOf,
  // `:size="drawerSize"` 在真组件里是 useDrawerSize 的 ref；模板期只需要一个值。
  drawerSize: '62%',
  // 模板的 `.fn-desc` 是 `v-html="renderInlineMarkdown(fn.description)"`；
  // 这里喂**真实现**，组 6 断的才是产品行为而不是测试里的副本。
  renderInlineMarkdown,
  onTry: (s: string) => { seen.try.push(s) },
  onInsert: (s: string) => { seen.insert.push(s) },
  onRun: () => {},
  formatResult: (v: unknown) => String(v),
}

let html = ''
/**
 * 按 `fn-name` 的位置把 HTML 切成一张张卡片。名字是数据，改数据不该改判据。
 *
 * ⚠️ 两处必须处理，否则判据会**假红**（不是假绿，但同样会掩盖真缺陷）：
 *   - 名字里的 `'` / `"` 在 HTML 里被转义成 `&#39;` / `&quot;`，而语料里就有
 *     `${repeat(arr, as='x')}` 这种带单引号的条目名 —— 不反转义就永远匹配不上，
 *     表现为「卡片没渲染出来」；
 *   - Vue 在 SSR 下会把模板注释输出成 `<!--…-->`，注释里若出现「试运行」这类词
 *     会被下面的文案判据当成真实按钮文案，所以切段前先剥掉注释。
 */
function unescapeHtml(s: string): string {
  return s.replace(/&#39;/g, "'").replace(/&quot;/g, '"')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')
}
function cardSlices(src: string): { name: string; body: string }[] {
  const clean = src.replace(/<!--[\s\S]*?-->/g, '')
  const hits = [...clean.matchAll(/<span class="fn-name">([^<]*)<\/span>/g)]
  return hits.map((hit, i) => ({
    name: unescapeHtml(hit[1]),
    body: clean.slice(hit.index!, i + 1 < hits.length ? hits[i + 1].index! : clean.length),
  }))
}
let cards: { name: string; body: string }[] = []

/* ===========================================================================
 * 2) 逐卡片真渲染：snippet 零按钮
 * ---------------------------------------------------------------------------
 * 逐条断而不是只断「按钮总数为 0」：后者在「只有 $if 没按钮、其余 7 条仍有」
 * 这种半吊子实现上照样是绿的。
 * ========================================================================= */
console.log('\n== 2) 逐卡片真渲染：snippet 零按钮 ==')
if (render) {
  // ⚠️ 必须把编译出的 render **挂成组件的 render 选项**，不能在自己的 setup 里
  //   手工 `render(ctx)` 调用 —— 编译产物签名是 `render(_ctx, _cache)` 且内部
  //   写 `_cache[n] = …` 缓存事件处理器；只传一个参数时 `_cache` 是 undefined，
  //   第一处 v-model（el-input 上的 `open`）就抛 `Cannot read properties of
  //   undefined`。挂成 render 选项后 Vue 会按 `(ctx, cache)` 正规调用。
  const app = createSSRApp({ setup: () => ctx, render: render as never })
  app.use(i18n)
  for (const [name, c] of Object.entries(STUBS)) app.component(name, c as never)
  // `v-loading` 是 element-plus 的指令，这里没有 element-plus。必须注册一个同名
  // 空指令，否则 `resolveDirective('loading')` 返回 undefined，
  // `withDirectives` 会在渲染时抛错。
  app.directive('loading', {})
  html = await renderToString(app)
  cards = cardSlices(html)

  ge(cards.length, ALL_FNS.length, `2.1 渲染出了 ${cards.length} 张卡片（>= 语料 ${ALL_FNS.length} 张）`)
  const byName = new Map(cards.map((c) => [c.name, c.body]))

  for (const fn of SNIPPETS) {
    const body = byName.get(fn.name)
    yes(body !== undefined, `2.2 snippet「${fn.name}」渲染出了卡片`)
    if (body === undefined) continue
    eq((body.match(/data-btn="el-button"/g) || []).length, 0, `★2.3 snippet「${fn.name}」零按钮`)
    yes(!body.includes('试运行'), `★2.4 snippet「${fn.name}」没有「试运行」`)
    yes(!body.includes('插入'), `★2.5 snippet「${fn.name}」没有「插入」`)
  }

  // 对照组：expr 与缺 kind 的条目必须**照常**给两个按钮。
  // 没有这一组，上面 8 条可能是「所有卡片都不给按钮」这种一刀切的假绿。
  for (const fn of PLAIN) {
    const body = byName.get(fn.name)
    yes(body !== undefined, `2.6 expr/缺kind「${fn.name}」渲染出了卡片`)
    if (body === undefined) continue
    eq((body.match(/data-btn="el-button"/g) || []).length, 2,
       `★2.7 expr/缺kind「${fn.name}」两个按钮都在（kind=${fn.kind ?? '缺失'}）`)
    yes(body.includes('试运行') && body.includes('插入'), `2.8 expr/缺kind「${fn.name}」两个按钮文案都在`)
  }
}

/* ===========================================================================
 * 3) snippet 卡片的展示形态
 * ---------------------------------------------------------------------------
 * 按钮不给之后右上角必须有占位，否则卡片头只剩函数名、右侧空一大块，
 * 用户以为这一类坏了。示例也要从单行 <code> 换成多行 <pre>，
 * 否则多行 JSON 片段会被挤成一坨。
 * ========================================================================= */
console.log('\n== 3) snippet 卡片的展示形态 ==')
{
  const byName = new Map(cards.map((c) => [c.name, c.body]))
  const snip = SNIPPETS.map((f) => byName.get(f.name)).filter((b): b is string => !!b)
  const plain = PLAIN.map((f) => byName.get(f.name)).filter((b): b is string => !!b)

  eq(snip.filter((b) => b.includes('class="fn-badge"')).length, snip.length,
     '3.1 每张 snippet 卡片都有 fn-badge 灰标')
  eq(snip.filter((b) => /class="fn-badge"[^>]*>\s*片段\s*</.test(b)).length, snip.length,
     '3.2 灰标文案是「片段」')
  eq(plain.filter((b) => b.includes('class="fn-badge"')).length, 0,
     '★3.3 expr/缺 kind 的卡片没有灰标（不能一刀切全标）')
  eq(snip.filter((b) => /<pre class="fn-eg fn-eg-multi"/.test(b)).length, snip.length,
     '3.4 snippet 示例用 <pre>（多行 JSON 保留缩进）')
  eq(plain.filter((b) => b.includes('fn-eg-multi')).length, 0,
     '3.5 expr 示例仍是单行 <code>（没有 fn-eg-multi）')
  // 灰标不能是个可点的假标签（有人图省事把按钮藏起来改成一个假按钮）
  eq(snip.filter((b) => /<button/.test(b)).length, 0, '3.6 snippet 卡片里一个 <button> 都没有')
  eq(snip.filter((b) => b.includes('class="fn-head-actions"')).length, 0,
     '3.7 snippet 卡片不渲染 .fn-head-actions 容器')
  yes(descriptor.styles.some((s) => s.content.includes('.fn-badge')),
     '3.8 .fn-badge 有样式定义（只挂 class 不写 CSS 会静默失效）')
  yes(descriptor.styles.some((s) => s.content.includes('.fn-eg-multi')),
     '3.9 .fn-eg-multi 有样式定义')
}

/* ===========================================================================
 * 4) 按钮真的能点，且调的是本卡 example
 * ---------------------------------------------------------------------------
 * 组 2 只断「按钮在不在」，断不了「点了会发生什么」。这里遍历 render 产出的
 * vnode 树（组件 vnode 的 props 里就挂着模板绑的 onClick），逐个真调用。
 * ========================================================================= */
console.log('\n== 4) 按钮接线（真调用 onClick）==')
{
  // ⚠️ 不自己再调 `render(ctx)`：编译产物签名是 `render(_ctx, _cache)`，单参数
  //   调用时 `_cache` 是 undefined，第一处 v-model 就抛异常（本脚本第一版踩过）。
  //   直接复用组 2 那次渲染时 stub 登记下来的按钮实例。
  seen.try.length = 0
  seen.insert.length = 0
  const buttons = REGISTERED
  ge(buttons.length, PLAIN.length * 2, `4.1（前提）渲染时登记到 ${buttons.length} 个按钮`)

  // 逐个真点：登记的 handler 就是模板绑在按钮上的那个处理器。
  // ⚠️ 每个按钮只调**它自己**那个处理器（「试运行」→ onTry、「插入」→ onInsert），
  //   所以不能断「每个按钮都调了一次 onTry」—— 那样等于要求两个按钮绑同一个函数。
  for (const b of buttons) b.handler()
  const tryBtns = buttons.filter((b) => b.label === '试运行')
  const insertBtns = buttons.filter((b) => b.label === '插入')
  eq(tryBtns.length, buttons.length / 2, `4.2a 一半是「试运行」（${tryBtns.length} / ${buttons.length}）`)
  eq(insertBtns.length, buttons.length / 2, `4.2b 一半是「插入」（${insertBtns.length} / ${buttons.length}）`)
  eq(seen.try.length, tryBtns.length, `4.2c 每个「试运行」调一次 onTry（${seen.try.length} 次）`)
  eq(seen.insert.length, insertBtns.length, `4.2d 每个「插入」调一次 onInsert（${seen.insert.length} 次）`)

  // 参数必须是**某张卡片自己的 example** —— 传错成别的条目、或传空，点下去就插错东西
  const examples = new Set(ALL_FNS.map((f) => f.example))
  const bad = [...seen.try, ...seen.insert].filter((s) => !examples.has(s))
  eq(bad, [], '★4.4 按钮传的参数都是某条卡片的 example（不是空串也不是编出来的）')
  const snippetsClicked = [...seen.try, ...seen.insert]
    .filter((s) => SNIPPETS.some((f) => f.example === s))
  eq(snippetsClicked, [], '★4.5 没有一次点击传的是 snippet 的 example（snippet 卡片点不到）')

  // 反向自证：expr / 缺 kind 的 example 确实被点到了（否则 4.4/4.5 可能整体为空）
  ge(new Set(seen.try.filter((s) => EXPRS.some((f) => f.example === s))).size, 2,
     '（对照）expr 卡片的示例被真的点到了（说明 4.2 不是空跑）')
  ge(new Set(seen.insert.filter((s) => NO_KIND.some((f) => f.example === s))).size, 2,
     '（对照）缺 kind 的存量卡片也点得到（说明不是只对后端标了 kind 的条目有效）')

  // 绑定与实现都要在（只有绑定没有实现 = 点了报错）
  const tpl = descriptor.template!.content
  yes(/@click="onTry\(fn\.example\)"/.test(tpl), '4.6 「试运行」绑的是 onTry(fn.example)')
  yes(/@click="onInsert\(fn\.example\)"/.test(tpl), '4.7 「插入」绑的是 onInsert(fn.example)')
  yes(/function onTry\s*\(/.test(scriptSrc), '4.8 onTry 有实现')
  yes(/function onInsert\s*\(/.test(scriptSrc), '4.9 onInsert 有实现')
  yes(/function isSnippet\s*\(/.test(scriptSrc), '4.10 isSnippet 有实现（不是只写了个 v-if 引用）')
  // ⚠️ 这里**曾经**有一条「模板里 isSnippet(fn) 至少被用三次」的源码文本断言，
  //   本轮删掉了：它是过度约束，会对等价实现假红。实测把
  //   `<component :is="isSnippet(fn) ? 'pre' : 'code'" :class="{…}">`
  //   改写成语义等价的 `<pre v-if="isSnippet(fn)"> / <code v-else>`（各写一次
  //   isSnippet，调用次数一样，但源码里 `isSnippet(fn)` 的字面量从 3 处变成 2 处），
  //   105 条里就它一条红 —— 而其余 104 条全绿，正说明那次重写没改行为。
  //   「模板真的用了 isSnippet 而不是内联字面量」已由 0.4 + 4.10 覆盖
  //   （抠不出 / 没实现就红），这条只是在数出现次数，不承载契约。
}

/* ===========================================================================
 * 5) 跨语言不变式
 * ---------------------------------------------------------------------------
 * 前端守卫的全部前提是「后端把该标的都标了」。后端 tests 里已有一条同口径断言，
 * 本组是**前端视角的复核**：万一那条被删了，这里还能独立发现「新加的 directive
 * 条目忘了标 kind」（前端会默默给它两个按钮）。只做文本核对，不 import python ——
 * scripts/ 必须保持纯 node、不联网、不依赖后端可执行。
 * ========================================================================= */
console.log('\n== 5) 跨语言不变式 ==')
{
  const manual = read(MANUAL)
  const byCat = (cat: string) =>
    manual.split('\n').filter((l) => new RegExp(`"category":\\s*"${cat}"`).test(l))

  const directive = byCat('directive')
  ge(directive.length, 8, `5.1 manual.py 里能认出 ${directive.length} 条 directive 条目`)
  eq(directive.filter((l) => !/"kind":\s*"snippet"/.test(l)).map((l) =>
       /"name":\s*"((?:[^"\\]|\\.)*)"/.exec(l)?.[1] ?? '(未命名)'),
     [], '★5.2 每条 directive 条目都写了 kind=snippet')

  const context = byCat('context')
  ge(context.length, 13, `5.3 manual.py 里能认出 ${context.length} 条 context 条目`)
  eq(context.filter((l) => !/"kind":\s*"expr"/.test(l)).length, 0,
     '5.4 每条 context 条目都写了 kind=expr')

  // faker_doc.py 批量生成的条目**不写** kind —— 这是「缺 kind 必须当 expr」这条
  // 前端判据的理由之一，也钉住它（改了就该同步改前端判据与本组）
  //
  // ⚠️ 截取函数体必须**从 `def faker_method_entries` 到下一个 `\ndef `**。
  //   第一版写成 `/def faker_method_entries[\s\S]*?\nreturn out|[\s\S]*?\n    entries\.sort/`，
  //   第二个分支从 index 0 就命中，匹配到的是「文件开头 → 第一个 entries.sort」
  //   整整 22623 字符的**前缀**（实测），而不是 1363 字符的函数体 —— `return out`
  //   根本不在该函数里（它在 `faker_locale_entries` 里）。今天恰好覆盖到目标区域
  //   所以 5.6 是绿的，但它断的不是它声称的东西：把 sort 挪到构造之前、
  //   或在函数尾部追加 `kind`，都会假绿。
  const fakerDoc = read('backend/app/template/faker_doc.py')
  const defAt = fakerDoc.indexOf('def faker_method_entries')
  const nextDef = fakerDoc.indexOf('\ndef ', defAt + 1)
  yes(defAt > -1, '5.5 找得到 faker_method_entries 的定义')
  yes(nextDef > defAt, '5.5b 找得到它后面的下一个函数定义（函数体右边界）')
  const batch = fakerDoc.slice(defAt, nextDef)
  ge(batch.length, 100, `5.5c 截到的函数体长度合理（${batch.length} 字符，不是整份文件）`)
  yes(batch.includes('entries.append'), '5.5d 函数体确实是构造条目的那段（自证截对了地方）')
  yes(!/"kind"/.test(batch), '★5.6 faker_method_entries 不写 kind（缺键路径真实存在）')

  // manual.py 里不该再有「前端还没消费 kind」这类过期承诺 —— 前端已落地且有守卫。
  eq(manual.split('\n')
       .map((l, i) => [i + 1, l] as const)
       .filter(([, l]) => /TODO\s*[（(]?\s*前端/.test(l))
       .map(([i]) => i),
     [], '★5.7 manual.py 里不再有「前端还没消费 kind」的 TODO（前端已落地并有守卫）')
}

/* ===========================================================================
 * 6) description 的 markdown 渲染（★用户直接看得见的那一层）
 * ---------------------------------------------------------------------------
 * 改前模板是 `{{ fn.description }}` 纯文本插值。后端 `manual.py` 的 61 条描述里有
 * 23 条写了 markdown（`**粗体**`、`` `代码` ``），用户**直接看到星号与反引号**
 * （例：`返回当前**本机时区**时间`）。
 *
 * **后端不能改**：同一份 description 也是 LLM 的副本 ——
 * `ai_knowledge.select_functions()` 把它原样拼进提示词
 * （`f"- {signature} {description} 示例：{example}"`），粗体在那里是要留的。
 * 所以只能前端渲染（`src/utils/markdown.ts`）。
 *
 * 本组两道：① 真 `manual.py` 的**全量** description 逐条渲染，可见文本必须一字不差；
 * ② 真模板渲染出的卡片 HTML 里必须出现 `<strong>`/`<code>` 且没有裸标记。
 * 只断「没有星号」不够 —— 把 markdown 直接 strip 掉同样能绿（那等于丢信息），
 * 所以 6.6 反向钉住「带 `**` 的必须渲染出 `<strong>`」。
 *
 * ⚠️ 本组覆盖不到：`faker.image` / `faker.xml` 那两条描述由 `faker_doc.py` 的
 * f-string 拼出（`f"{desc}**需要安装 {dep}**…"`），源码片段单独渲染会**假红**
 * （`{desc}` 占位符的收尾字符不是汉字，flanking 判定与真值不同）。它们与其余 10 条
 * 同字段、同 util、同形状，由 6.8~6.10 的真模板接线断言覆盖。
 * ========================================================================= */
console.log('\n== 6) description 的 markdown 渲染 ==')
{
  /** Python 双引号字面量的转义还原（`\'` 在 Python 合法但 JSON.parse 不认）。 */
  const pyUnesc = (t: string): string =>
    t.replace(/\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)/g, (_m, e: string) => {
      if (e[0] === 'u' || e[0] === 'x') return String.fromCharCode(parseInt(e.slice(1), 16))
      return ({ n: '\n', t: '\t', r: '\r', '0': '\0', '\\': '\\', '"': '"', "'": "'", '/': '/' } as Record<string, string>)[e] ?? e
    })
  /** 读一个双引号字面量，返回 [值, 结束下标]。 */
  const readPyStr = (src: string, at: number): [string, number] => {
    let i = at + 1, out = ''
    while (i < src.length) {
      if (src[i] === '\\') { out += pyUnesc(src.slice(i, i + 2)); i += 2; continue }
      if (src[i] === '"') return [out, i + 1]
      out += src[i]; i++
    }
    throw new Error(`未闭合的字符串字面量（下标 ${at}）`)
  }
  /**
   * 读 `"description":` 后面的**整个字符串表达式**。三种写法都要认（实测各占若干条）：
   *   ① 单行字面量；② 括号包起来的跨行**隐式拼接**（`("…" \n "…")`，6 条）；
   *   ③ `f"…"` 前缀（2 条，`{_LOOP_VARS}` 这类插值原样留下当普通文本）。
   * 不认某种写法时返回值是**空串**，6.2 专门断这个 —— 否则漏掉的条目会静默不参与
   * 检查（第一版就漏了 8 条，其中 2 条正是带 `**` 的）。
   */
  const readPyStrExpr = (src: string, at: number): string => {
    let i = at, depth = 0, out = ''
    for (;;) {
      while (i < src.length && /\s/.test(src[i])) i++
      if ('fFrRbBuU'.includes(src[i]) && src[i + 1] === '"') { i++; continue }
      if (src[i] === '(') { depth++; i++; continue }
      if (src[i] === '"') { const [v, n] = readPyStr(src, i); out += v; i = n; continue }
      if (src[i] === ')') { depth--; i++; if (depth <= 0) break; continue }
      break
    }
    return out
  }
  const manual = read(MANUAL)
  const descs: string[] = []
  for (const hit of manual.matchAll(/"description":\s*/g)) {
    descs.push(readPyStrExpr(manual, hit.index! + hit[0].length))
  }

  const unesc = (t: string): string => t
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&')
  /** 渲染结果 → 用户实际看到的文本 */
  const visible = (html: string): string => unesc(html.replace(/<[^>]+>/g, ''))
  const stripMarkers = (t: string): string => t.replace(/\*\*/g, '').replace(/`/g, '')

  ge(descs.length, 55, `6.1 从 manual.py 解析出 ${descs.length} 条 description`)
  eq(descs.filter((d) => !d).length, 0,
     '★6.2 没有解析成空串的条目（有 = 出现了提取器不认识的写法，那些条目会静默逃检）')

  const withMd = descs.filter((d) => /\*\*|`/.test(d))
  ge(withMd.length, 20, `6.3 语料里带 markdown 的描述 ${withMd.length} 条（改前它们全都裸显）`)

  const stillRaw = withMd.filter((d) => {
    const h = renderInlineMarkdown(d)
    return h.includes('**') || h.includes('`')
  })
  eq(stillRaw.map((d) => d.slice(0, 24)), [],
     '★6.4 没有一条描述渲染后还留着裸 `**` 或反引号')

  const textChanged = withMd.filter((d) => visible(renderInlineMarkdown(d)) !== stripMarkers(d))
  eq(textChanged.map((d) => d.slice(0, 24)), [],
     '★6.5 渲染只加标签、不改可见文本（谁在描述里写了真 HTML 标签，这里就红）')

  const bold = descs.filter((d) => d.includes('**'))
  ge(bold.length, 10, `6.6a 语料里带 \`**\` 的描述 ${bold.length} 条`)
  eq(bold.filter((d) => !renderInlineMarkdown(d).includes('<strong>')).length, 0,
     '★6.6b 带 `**` 的描述都渲染出了 <strong>（防「把 markdown strip 掉」式假绿）')
  ge(withMd.filter((d) => d.includes('`') && renderInlineMarkdown(d).includes('<code>')).length, 20,
     '6.7 带反引号的描述渲染出了 <code>')

  // 变异对照：证明渲染器**真在按 CommonMark 判**，不是无脑 strip。
  // 这条串的强调对在 flanking 规则下不成立（闭合 `**` 前是 `」`、后是汉字），
  // 正确行为是**留下裸 `**`** —— 无脑 strip 的实现会让这条红。
  const raw = renderInlineMarkdown('外加两个按钮——**「应用」**写入变量行')
  yes(raw.includes('**'), '★6.8 变异对照：flanking 不成立的写法仍留下裸 `**`（渲染器真在判）')

  // 真模板接线：util 接上了没有（6.4~6.7 断的是 util，这里断的是模板用了它）
  const FN_MD = {
    name: 'now_md', category: 'time', signature: 'now_md()',
    description: '返回当前**本机时区**时间，格式化见 `datetime`。',
    example: '${now_md()}', returns: 'str',
  }
  const app2 = createSSRApp({
    setup: () => ({
      ...ctx, categories: [{ key: 'time', label: '时间' }], activeCat: 'time',
      functions: [FN_MD], functionsOf: () => [FN_MD], totalOf: () => 1,
    }),
    render: render as never,
  })
  app2.use(i18n)
  for (const [name, c] of Object.entries(STUBS)) app2.component(name, c as never)
  app2.directive('loading', {})
  const html2 = await renderToString(app2)
  const descHtml = /<div class="fn-desc"[^>]*>([\s\S]*?)<\/div>/.exec(html2)?.[1] ?? ''
  yes(descHtml.includes('<strong>本机时区</strong>'),
      '★6.9 真模板渲染出 <strong>（描述走的确实是 renderInlineMarkdown，不是纯文本插值）')
  yes(descHtml.includes('<code>datetime</code>'), '6.10 真模板渲染出 <code>')
  yes(descHtml !== '' && !descHtml.includes('**') && !descHtml.includes('`'),
      '★6.11 卡片 HTML 里没有裸 `**` / 反引号（用户看到的就是这一段）')
}

/* ---------------------------------------------------------------------------
 * 变异验证（改坏源码，确认这里变红）—— 见 README「变异验证」一节：
 *   FN_LIBRARY_SRC=/tmp/mutant.vue node --experimental-strip-types \
 *     scripts/function-library-snippet.test.mts
 * 把真模板里的 `v-if="isSnippet(fn)"` 去掉后，组 2 的 8 条「零按钮」必红。
 * ------------------------------------------------------------------------- */
console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log(`全部通过（function-library-snippet：${pass} 条断言）`)