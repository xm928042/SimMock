import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import postcss from 'postcss'
import { compileStyle, parse as parseSfc } from 'vue/compiler-sfc'
import { classOf, collectElements } from './guard-sfc.mts'

const source = readFileSync(new URL('../src/composables/useDrawerSize.ts', import.meta.url), 'utf8')
assert.match(source, /computed\(/)
assert.match(source, /ref\(0\)/)
assert.match(source, /window\.innerWidth/)
assert.match(source, /addEventListener\('resize'/)
assert.match(source, /removeEventListener\('resize'/)
assert.match(source, /onMounted\(/)
assert.match(source, /onUnmounted\(/)
assert.match(source, /viewportWidth\.value < breakpoint/)

const consumers = [
  ['../src/components/workbench/DataBankDrawer.vue', "'64%', '95%'"],
  ['../src/components/workbench/ExampleEditor.vue', "'420px', '92%'"],
  ['../src/components/workbench/FunctionLibrary.vue', "'40%', '95%'"],
  ['../src/components/workbench/LogDetailDrawer.vue', "'55%', '95%'"],
  ['../src/components/workbench/ManualDrawer.vue', "'62%', '95%'"],
  ['../src/components/workbench/TryRunner.vue', "'40%', '95%'"],
]
for (const [path, sizes] of consumers) {
  const component = readFileSync(new URL(path, import.meta.url), 'utf8')
  assert.match(component, /useDrawerSize/)
  assert.ok(component.includes(sizes), `${path} must keep its documented desktop/mobile sizes`)
}

/* 2026-11-23：手册正文有 42em 行长闸门（14px → 588px），抽屉若继续吃满 62vw，
   大屏右侧会空一大块（1920 屏实测 390px）。上限 840 =
   588 + 目录 160 + 列距/内距 52 + 滚动条/呼吸 40（见组件内注释）。
   ⚠️ 判据不能用原始文本正则：注释行能冒充 class、注释掉的规则、后置同名覆盖、
   @media 内规则都能骗过「文本里存在这串字符」（独立审计 P2 实测）。
   故：模板走 SFC AST（注释节点不入树），CSS 走编译产物 + PostCSS 顶层求值。 */
const manualSource = readFileSync(
  new URL('../src/components/workbench/ManualDrawer.vue', import.meta.url),
  'utf8',
)
const { descriptor, errors: sfcErrors } = parseSfc(manualSource)
assert.equal(sfcErrors.length, 0, 'ManualDrawer.vue must parse')
const drawers = collectElements(descriptor.template?.ast)
  .map((entry) => entry.node)
  .filter((node) => node.tag === 'el-drawer')
assert.equal(drawers.length, 1, 'ManualDrawer must render exactly one <el-drawer>')
assert.ok(
  classOf(drawers[0]).includes('manual-drawer'),
  'class="manual-drawer" must be on <el-drawer> itself (AST, not a comment or inner node)',
)

/* 编译每个 style 块：scoped 块里的普通 `.manual-drawer` 会带 [data-v-x]，而
   el-drawer 被 Teleport 到 body、根节点拿不到父 scope，实际匹配不到；只有
   `:global(.manual-drawer)` 或非 scoped 块才会编译成裸 `.manual-drawer`。 */
const compiledCss = descriptor.styles.map((style, index) => {
  const compiled = compileStyle({
    source: style.content,
    filename: 'ManualDrawer.vue',
    id: `data-v-manual-${index}`,
    scoped: Boolean(style.scoped),
  })
  assert.equal(compiled.errors.length, 0, `style block #${index} must compile`)
  return compiled.code
}).join('\n')
const cssRoot = postcss.parse(compiledCss)
let manualCap: string | null = null
cssRoot.walkRules((rule) => {
  // 只认顶层规则：@media/@supports 里的不算（桌面全宽下不生效）。
  if (rule.parent?.type !== 'root') return
  if (!rule.selectors.some((selector) => selector.trim() === '.manual-drawer')) return
  // 同选择器按源序取最后一条声明（后置覆盖必须被看见）。
  rule.walkDecls('max-width', (decl) => { manualCap = decl.value.trim() })
})
assert.equal(
  manualCap,
  '840px',
  'manual drawer cap must target the teleported root (global or :global) with max-width:840px',
)
console.log('drawer-size: responsive lifecycle, 6 consumers, manual width cap passed')
