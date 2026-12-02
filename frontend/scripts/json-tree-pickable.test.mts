// JsonTreeView 的 `pickable` 护栏：**真组件**逐字节一致 + 四类可点节点（规格 §4）
//
// ## 为什么这个脚本要起一个 vite
// 「`pickable=false` 的 DOM 与加这个 prop 之前逐字节一致」是 10 个预览框使用方的
// 护栏，而仓里没有 jsdom / @vue/test-utils（规格 §9 第 ④ 条：CI 挂不了真组件的
// 那类断言）。所以这里走**另一条**真组件的路：vite 的 `ssrLoadModule` 直接加载
// **真实的 `JsonTreeView.vue`**（含真实模板与真实 `walkJson`），再用
// `vue/server-renderer` 渲染成 HTML 逐字节比对。
//   - `middlewareMode: true` + `appType: 'custom'` ⇒ **不监听任何端口**
//     （不是另起 dev server，更不是 5174）
//   - 基线是「加这个 prop 之前」的渲染结果，**先跑一次记下来**，见下方常量；
//     变异验证 = 把 `jpathFor` 里的 `props.pickable` 去掉，下面第 1 组必须变红。
//
// ## 唯一允许的归一化
// `data-v-xxxxxxxx`（scoped CSS 的 id，由**文件路径**哈希而来、与源码内容无关）。
// 换环境（NODE_ENV 不同会让 vue 插件切到按内容哈希）时它会变，而它不是 DOM 内容。
// 其余一个字节都不归一化。

import { createHash } from 'node:crypto'

import { createServer } from 'vite'
import { renderToString } from 'vue/server-renderer'
import { createSSRApp, h } from 'vue'

import { i18n } from '../src/locales/index.ts'

let fails = 0
let checks = 0
function ok(label: string) { checks++; console.log(`✓ ${label}`) }
function bad(label: string, detail = '') { checks++; fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) bad(label, `实际 ${a}\n    期望 ${e}`)
  else ok(label)
}

const norm = (s: string) => s.replace(/ data-v-[0-9a-f]+/g, '')

/**
 * ⚠️ 2026-10-29（i18n 迁移）：JsonTreeView 现在走 `useI18n()`，渲染它的 app
 * **必须装 i18n 插件**，否则 useI18n 直接抛错。语言钉死 zh-CN —— 下面的基线
 * sha 是中文渲染结果，跟着跑测机器的语言漂就不是基线的错。
 */
i18n.global.locale.value = 'zh-CN'
function ssrApp(root: { render: () => unknown }) {
  const app = createSSRApp(root as never)
  app.use(i18n)
  return app
}
const sha = (s: string) => createHash('sha256').update(s).digest('hex')

/** 语料：四类节点各至少一个 + 数字的 6 类分歧 + 空容器 + 深一层。 */
const DOC = {
  rows: [
    { user_id: 19, token: 'Bearer eyJabc' },
    { user_id: 20, token: 'Bearer eyJdef' },
  ],
  meta: { empty_obj: {}, empty_arr: [], flag: true, nothing: null },
  row_count: 2,
}

/**
 * **基线**（2026-09-30 在改动之前跑 `/tmp` 探针记下，`pickable` 未传 = 默认 false）：
 * 四个渲染形态各自归一化后的 sha256。改动之后这四个数**一个都不许变**。
 * `json` 这一条覆盖了本次新增的键名 / 容器 / 根三类属性 —— 它们在 pickable=false
 * 时必须完全不存在，而不是「值为空」。
 */
const BASELINE: Record<string, { sha256: string; len: number; jpath: number }> = {
  json: { sha256: 'ffd053a9b7f326d38d237c0def0bd9a16cf28b30c26bce76771b1e2908605c88', len: 6139, jpath: 0 },
  xml: { sha256: 'f2670482abe11909f61486c32103077daa53fbdc7deacb3b3dff85a6f27097fa', len: 1283, jpath: 0 },
  text: { sha256: '5b8d7a6431cd898656cba9d5aebeee2ea239622619cf2ff63977cdf7752a89e8', len: 734, jpath: 0 },
  fallback: { sha256: '40f619193192baa0b00b0c5da89281941e4af176da0ddc317293395d866cf82d', len: 421, jpath: 0 },
}

const CASES: Record<string, Record<string, unknown>> = {
  json: { text: JSON.stringify(DOC) },
  xml: { text: '<root a="1"><kid>t</kid></root>' },
  text: { text: 'line one\nline two\nline three' },
  fallback: { text: '{not json' },
}

async function renderAll(props: Record<string, unknown>): Promise<Record<string, string>> {
  const out: Record<string, string> = {}
  for (const [name, extra] of Object.entries(CASES)) {
    const app = ssrApp({ render: () => h(Comp, { ...extra, ...props }) })
    out[name] = norm(await renderToString(app))
  }
  return out
}

/** 从渲染出的 HTML 里抽出所有 `class="X" ... data-jpath="P"` 的 (class, path) 对。 */
function jpaths(html: string): [string, string][] {
  const out: [string, string][] = []
  for (const m of html.matchAll(/<span([^>]*)>/g)) {
    const attrs = m[1]
    const cls = /class="([^"]*)"/.exec(attrs)?.[1] ?? ''
    const jp = /data-jpath="([^"]*)"/.exec(attrs)?.[1]
    if (jp !== undefined) out.push([cls, jp])
  }
  return out
}

const ROOT = new URL('..', import.meta.url).pathname
const server = await createServer({
  root: ROOT,
  configFile: `${ROOT}/vite.config.ts`,
  logLevel: 'silent',
  server: { middlewareMode: true, hmr: false },
  appType: 'custom',
})
let Comp: any
try {
  const mod = await server.ssrLoadModule('/src/components/common/JsonTreeView.vue')
  Comp = mod.default

  // ==========================================================================
  // 1. pickable=false：与「加这个 prop 之前」逐字节一致（10 个使用方的护栏）
  // ==========================================================================
  {
    const html = await renderAll({})
    for (const [name, base] of Object.entries(BASELINE)) {
      const got = html[name]
      eq(got.length, base.len, `${name}: 归一化后长度不变`)
      eq(sha(got), base.sha256, `${name}: 归一化后逐字节一致（sha256）`)
      eq((got.match(/data-jpath/g) || []).length, base.jpath, `${name}: 一个 data-jpath 都不多`)
    }
    // 反向自证：pickable=true 时**确实**有属性（否则上面那组是恒真的）
    const on = await renderAll({ pickable: true })
    ok('对照组：同一段文本 pickable=true 时属性存在（否则上一组是恒真的）')
    if ((on.json.match(/data-jpath/g) || []).length === 0) {
      bad('对照组：pickable=true 竟然一个 data-jpath 都没有')
    }
    // 显式 false 与不传必须一致（withDefaults 的默认值就是 false）
    const appFalse = ssrApp({ render: () => h(Comp, { text: CASES.json.text, pickable: false }) })
    eq(sha(norm(await renderToString(appFalse))), BASELINE.json.sha256, '显式 pickable=false 与不传逐字节一致')
  }

  // ==========================================================================
  // 2. 四类可点节点各产出一条正确路径（规格 §4.1）
  // ==========================================================================
  {
    const html = (await renderAll({ pickable: true })).json
    const got = jpaths(html)
    const paths = got.map(([, p]) => p)
    // 叶子：值自己
    ok(`pickable=true 共落 ${paths.length} 个 data-jpath`)
    eq(paths.includes('$.rows[0].user_id'), true, '叶子 → $.rows[0].user_id')
    eq(paths.includes('$.row_count'), true, '顶层叶子 → $.row_count')
    eq(paths.includes('$.meta.empty_arr'), true, '空数组叶子 → $.meta.empty_arr')
    // 键名：它**值**的路径（JSONPath 寻址的是值）
    eq(paths.includes('$.rows[0].token'), true, '键名 → 它值的路径 $.rows[0].token')
    eq(got.filter(([c, p]) => c === 'jk-key' && p === '$.rows[0].token').length, 1,
       '键名本身挂属性（jk-key 上的 path 是它值的路径）')
    // 容器：容器自己的路径
    eq(paths.includes('$.rows'), true, '容器 → 它自己的路径 $.rows')
    eq(paths.includes('$.meta.empty_obj'), true, '空容器 {} → 自己的路径')
    // 根：$
    eq(paths.includes('$'), true, '根 → $')
    eq(got.filter(([, p]) => p === '$').length, 2, '根的 `{` 与收尾 `}` 都落 $')
    // 数组下标与数字对象键必须仍然可区分（回归：这是 bracket 规则存在的理由）
    eq(paths.filter((p) => p === '$.rows[0]').length, 2, '元素容器的开/闭花括号各落一次 $.rows[0]')
    eq(paths.includes('$.rows.0'), false, '绝不能产出零命中的点接下标形态')
    // 结构完整性：所有落点成对且括号配平
    eq(paths.every((p) => (p.match(/\[/g) || []).length === (p.match(/\]/g) || []).length), true,
       '每条路径括号配平')
  }

  // ==========================================================================
  // 3. 收起行：`.jt-summary` 不落属性，键名仍可点
  //    （collapseThreshold=0 + initialDepth=0 ⇒ 只有根展开，深度 ≥1 全收起）
  // ==========================================================================
  {
    const app = ssrApp({
      render: () => h(Comp, { text: CASES.json.text, pickable: true, collapseThreshold: 0, initialDepth: 0 }),
    })
    const html = norm(await renderToString(app))
    const got = jpaths(html)
    eq(got.some(([c]) => c.includes('jt-summary')), false, '收起的 […] 摘要不落 data-jpath（它是展开控件）')
    eq(got.some(([c, p]) => c === 'jk-key' && p === '$.rows'), true, '收起行的键名仍落它容器的路径 $.rows')
    eq(got.some(([, p]) => p === '$.rows[0]'), false, '收起后深层节点不在 DOM 上（所以也拿不到路径）')
    eq(got.some(([, p]) => p === '$'), true, '根仍然可点 → $')
  }

  // ==========================================================================
  // 4. XML / 纯文本 / 退化 pre：pickable=true 也不落属性（存量不变）
  // ==========================================================================
  {
    const html = await renderAll({ pickable: true })
    for (const name of ['xml', 'text', 'fallback'] as const) {
      eq((html[name].match(/data-jpath/g) || []).length, 0, `${name}: pickable=true 也不落 data-jpath`)
    }
  }
} finally {
  await server.close()
}

if (fails) { console.error(`\njson-tree-pickable：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（json-tree-pickable：${checks} 条断言）`)
