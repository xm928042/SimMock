/**
 * 预览文本高亮的 XSS 转义守卫（2026-11-17）。
 *
 * 为什么需要：`AssetResponsePreview.vue` 的 text/json 分支最终由
 * `JsonTreeView.vue` 的 `v-html="line"` 渲染，行内容是 `highlightBody()`
 * （先 escapeHtml 再套 span）的产物。`asset-response-card.test.mts` 里那条
 * `!/v-html/.test(preview)` 只扫 wrapper 组件，扫不到子组件，也扫不到
 * `escapeHtml` 被改坏 —— 2026-11-17 变异实测：把 escapeHtml 改成恒等函数，
 * asset-response-card / asset-preview / json-tree-pickable 三条守卫仍全绿。
 *
 * 本文件钉的是「v-html 的输入只含我们生成的 span」这一条，不重复测配色。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/highlight-escape.test.mts
 */
import { highlightBody, textLinesForPreview } from '../src/utils/highlight.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const ALLOWED_TAGS = new Set(['span'])
/** 提取输出里的标签名（只会命中真实的 `<tag`，`&lt;tag` 不算）。 */
const tagsOf = (html: string) =>
  [...html.matchAll(/<\/?([a-zA-Z][\w-]*)/g)].map((m) => m[1].toLowerCase())

/** 覆盖 preview 的 text 分支会走到的三种嗅探：XML / JSON / 纯文本。 */
const PAYLOADS = [
  '<img src=x onerror=window.__xss=1>',
  '"><img src=x onerror=window.__xss=1>',
  '<a href="javascript:window.__xss=1">x</a>',
  '<!--<script>window.__xss=1</script>-->',
  '<?xml version="1.0"?><svg onload=window.__xss=1>',
  `<notatag attr='"><img src=x onerror=window.__xss=1>'>`,
  '{"x":"</span><img src=x onerror=window.__xss=1>"}',
  'hello <img src=x onerror=window.__xss=1>',
  '<script>window.__xss=1</script>',
]

console.log('\n== 1) highlightBody 的输出只允许 span ==')
for (const payload of PAYLOADS) {
  const html = highlightBody(payload)
  const bad = tagsOf(html).filter((t) => !ALLOWED_TAGS.has(t))
  yes(bad.length === 0,
    `${JSON.stringify(payload.slice(0, 28))} 无危险标签（实际 ${bad.join(',') || '无'}）`)
  yes(!/<(?:img|script|svg|iframe|a)\b/i.test(html),
    `${JSON.stringify(payload.slice(0, 28))} 不产出危险标签`)
  if (payload.includes('<')) {
    yes(html.includes('&lt;'),
      `${JSON.stringify(payload.slice(0, 28))} 原文以转义形式保留（不是把内容整段丢掉）`)
  }
}

console.log('\n== 2) v-html 实际输入（切行后）仍只允许 span ==')
for (const payload of PAYLOADS) {
  const res = textLinesForPreview(highlightBody(payload))
  if (res.kind !== 'lines') { yes(true, `${JSON.stringify(payload.slice(0, 28))} 非行渲染，跳过`); continue }
  const bad = res.lines.flatMap(tagsOf).filter((t) => !ALLOWED_TAGS.has(t))
  yes(bad.length === 0,
    `${JSON.stringify(payload.slice(0, 28))} 每行无危险标签（实际 ${bad.join(',') || '无'}）`)
}

console.log('\n== 3) 反例：普通文本/合法 JSON/XML 不被吞 ==')
yes(highlightBody('hello <world>').includes('hello'), '普通文本保留原文')
yes(highlightBody('{"a":1}').includes('jk-num'), '合法 JSON 仍着色（不是全部退化成纯文本）')
yes(highlightBody('<root><x/></root>').includes('xk-tag'), '合法 XML 仍着色')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.error('有断言失败'); process.exit(1) }
console.log('全部通过')
