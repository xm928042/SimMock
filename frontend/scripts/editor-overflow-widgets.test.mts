// 守卫：本仓两个 monaco 编辑器实例都必须开 fixedOverflowWidgets。
//
// 为什么值得一个文件：2026-10-15 实测（1600×1000 + Playwright）发现，
// TemplateEditor 里把光标贴到编辑器可视区底部触发补全时，monaco 把「装不下」
// 的浮层挂进 .monaco-editor 下的 .overflowingContentWidgets 并用
// position:absolute（contentWidgets.js：setPosition(_fixedOverflowWidgets &&
// allowEditorOverflow ? 'fixed' : 'absolute')），而它的外层容器 .tpl-editor 是
// overflow:hidden（圆角裁切）——浮层因此被裁：
//   浮层 rect [1124,723,1556,765] vs 容器 [931,399,1533,761]
//   右边缘越界 23px、下边缘越界 4px；越界处 elementFromPoint 命中的是外层
//   .code-card 而不是浮层（overflow 裁切同时裁掉命中测试），即那 23px 真的
//   看不见。开 fixedOverflowWidgets 后浮层改走 _layoutBoxInPage（页面坐标 +
//   按窗口夹逼），同一坐标点命中变为浮层自身，越界条带从 3 种颜色变成 33 种
//   （含主题选中行色 #04395e）。
// hover 提示走同一条路径：ContentHoverWidget extends ResizableContentWidget，
// 而 ResizableContentWidget.allowEditorOverflow = true，与 suggest 同一个容器。
//
// 本守卫只断「选项还在且为 true」（真正的可见性要浏览器，上面那次实测即人工
// 验收）。删掉这行 = 补全列表与 hover 提示重新被容器裁切，正是本次要防的回归。
//
// ⚠️ 断言锚点：必须落在 monaco.editor.create(...) 的**选项对象字面量内部**，
// 且先剥掉注释。否则文件里解释这件事的注释本身就含 "fixedOverflowWidgets"
// 字样，把选项删了守卫照样恒绿（本文件下方注释里就写了这个词）。
// 2026-10-15 用变异实证过：删掉选项 → 本守卫红；恢复 → 绿。
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
const read = (...p: string[]) => readFileSync(join(root, ...p), 'utf8')

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}

/** 从 openBrace（须为 '{'）起按花括号配对取出整个块（含两侧花括号）；配不平返回 ''。 */
function braceBlock(text: string, openBrace: number): string {
  let depth = 0
  for (let i = openBrace; i < text.length; i++) {
    if (text[i] === '{') depth++
    else if (text[i] === '}' && --depth === 0) return text.slice(openBrace, i + 1)
  }
  return ''
}

/**
 * 取出 `monaco.editor.create(<host>, { ... })` 的选项对象并剥掉注释。
 * 剥注释是为了让断言只看代码、不看解释性文字（见文件头 ⚠️ 段）。
 * 选项对象里目前没有含 `//` 的字符串字面量，所以简单剥离是安全的；
 * 将来若加了 URL 之类的字面量，需要换成 tokenizer 级剥离。
 */
function createOptionsOf(src: string): string {
  const head = /monaco\.editor\.create\([^,]+,\s*\{/.exec(src)
  if (!head) return ''
  const open = head.index + head[0].length - 1
  const block = braceBlock(src, open)
  return block.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
}

// ---- 1) TemplateEditor（响应模板编辑器，浮层被 .tpl-editor{overflow:hidden} 裁）----
const tpl = read('src', 'components', 'workbench', 'TemplateEditor.vue')
const tplOpts = createOptionsOf(tpl)
eq(tplOpts !== '', true, 'TemplateEditor：能找到 monaco.editor.create(...) 的选项对象')
eq(
  /\bfixedOverflowWidgets\s*:\s*true\b/.test(tplOpts),
  true,
  'TemplateEditor 的 create 选项里必须有 fixedOverflowWidgets: true',
)
// 容器仍必须是 overflow:hidden（圆角裁切是这个选项存在的理由）；
// 若哪天改成 visible，本选项就没必要了——那时应当连着这条断言一起删。
eq(
  /\.tpl-editor\s*\{[^}]*overflow\s*:\s*hidden/.test(tpl),
  true,
  '.tpl-editor 仍是 overflow:hidden（本选项的前提）',
)

// ---- 2) VarInput（单行变量框，2026-09-20 踩过同一个坑）----
const varInput = read('src', 'components', 'workbench', 'VarInput.vue')
const varOpts = createOptionsOf(varInput)
eq(varOpts !== '', true, 'VarInput：能找到 monaco.editor.create(...) 的选项对象')
eq(
  /\bfixedOverflowWidgets\s*:\s*true\b/.test(varOpts),
  true,
  'VarInput 的 create 选项里必须有 fixedOverflowWidgets: true',
)

// ---- 3) 本仓只有这两个 monaco 实例；多出实例就得一并检查 ----
const allSources = [
  ['src/components/workbench/TemplateEditor.vue', tpl],
  ['src/components/workbench/VarInput.vue', varInput],
] as const
for (const [file, src] of allSources) {
  const n = (src.match(/monaco\.editor\.create\(/g) || []).length
  eq(n, 1, `${file} 只有一个 create 调用（多出来的实例也要开这个选项）`)
}

// ---- 4) hover contribution 的加载点（TemplateEditor 自己没引，靠 VarInput 顺带）----
// 2026-10-15 查证：TemplateEditor 只动态引了 folding + suggestController，**没有**
// 引 hoverContribution；编辑器上之所以有 hover 部件，是因为 VarInput.vue 顶部有一条
// 静态 `import '.../contrib/hover/browser/hoverContribution.js'`，而 KvEditor →
// VarInput 是 ExampleEditor 的静态依赖，该 chunk 一加载就把 hover 贡献注册进了
// monaco 全局（monaco 的 contrib 注册是模块级单例）。这条耦合很脆：谁把 VarInput
// 从 KvEditor 里摘掉、或把那条 import 改成动态，响应模板编辑器的 hover 提示就会
// **静默消失**（与 2026-10-12 那次 suggest 失效同一类故障）。
eq(
  /^import 'monaco-editor\/esm\/vs\/editor\/contrib\/hover\/browser\/hoverContribution(\.js)?'/m.test(varInput),
  true,
  'VarInput 必须静态引入 hoverContribution（TemplateEditor 的 hover 依赖它）',
)
// TemplateEditor 自己若也引了，那更好；但当前事实是没有——把事实钉住，改了就红。
eq(
  /hoverContribution/.test(tpl),
  false,
  'TemplateEditor 目前不引 hoverContribution（引了就该更新本条与上一条的说明）',
)

if (fails) {
  console.error(`\neditor-overflow-widgets：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（editor-overflow-widgets：${checks} 条断言）`)
