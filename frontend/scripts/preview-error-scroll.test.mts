// 守卫：实时预览的提示区必须可达（不被 overflow:hidden 裁掉）。
//
// 2026-11-16 实测（Playwright，/projects/57/workbench/apis/435）：
//   ① 错误分支：.preview-error 高 187px，.preview-output 仅 98px
//      （clientHeight 98 / scrollHeight 259），overflow-y:hidden
//      → 底部 161px 被裁且无滚动条。
//   ② preview.ok + warning：容器 98px，.preview-warns 高 88.8px 却只露 6px
//      （正文框 .mp-body-box 是 flex:1 1 0，吃光剩余高度）。
//
// 修法：
//   - 无正文框的分支（!preview.ok）给 .preview-output 加
//     `preview-output--scroll`，由后置 CSS 放开 overflow-y:auto；
//   - 有正文框时 warning/suppressed 包进 `.preview-footnotes--with-body`，
//     限高 40% 自己滚动。
//
// 本守卫用 PostCSS 解析 `<style scoped>`，钉住四类会让修复静默失效的形态：
//   A. 类绑错元素（例如绑到子组件上，父容器仍是 hidden）；
//   B. 规则被移到 base 规则之前（同特异度时靠源码顺序）；
//   C. base 规则加 !important；
//   D. 规则被包进 @media / at-rule（存在但永不生效）。
// 模板断言先剥 HTML 注释，防注释里的同样字符串冒充。
//
// ⚠️ 仍是源码形状 smoke，不是运行时验证：真正的验收是 Playwright
// computed style + 实际滚动到底。变异实证见提交说明。
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import postcss from 'postcss'

const here = dirname(fileURLToPath(import.meta.url))
const src = readFileSync(
  join(here, '..', 'src', 'components', 'workbench', 'ExampleEditor.vue'),
  'utf8',
)

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) {
    pass++
    console.log(`✓ ${label}`)
  } else {
    fails++
    console.error(`✗ ${label}`)
  }
}

// ---------- 模板 ----------
const template = src.slice(0, src.indexOf('<style scoped>')).replace(/<!--[\s\S]*?-->/g, '')

// A. 两条渲染路径（内嵌预览 / 放大浮层）都必须把类绑在 .preview-output 本身。
const scrollTag = /<div\s+v-else\s+class="preview-output"\s+:class="\{ 'preview-output--scroll': !preview\?\.ok \}">/g
const scrollTags = template.match(scrollTag) || []
yes(
  scrollTags.length === 2,
  `内嵌预览与放大浮层都把 preview-output--scroll 绑在 .preview-output 上（实测 ${scrollTags.length} 处，需 2 处）`,
)

// P1 修复：warning/suppressed 必须有独立的限高滚动区。
const footnoteWrap =
  /class="preview-footnotes"\s+:class="\{ 'preview-footnotes--with-body': !!preview\?\.ok \}"/g
const footnoteWraps = template.match(footnoteWrap) || []
yes(
  footnoteWraps.length === 1,
  `warning/suppressed 包进 .preview-footnotes 并限定 with-body 形态（实测 ${footnoteWraps.length} 处，需 1 处）`,
)

// ---------- CSS（PostCSS 解析，注释/字符串不参与） ----------
const styleMatch = src.match(/<style scoped>([\s\S]*?)<\/style>/)
yes(!!styleMatch, '能找到 <style scoped> 块')
if (!styleMatch) {
  console.log(`\npreview-error-scroll: ${pass} passed, ${fails} failed`)
  process.exit(1)
}
const root = postcss.parse(styleMatch[1])
const topRules: any[] = []
root.walkRules((rule: any) => {
  if (rule.parent === root) topRules.push(rule)
})
const decl = (rule: any, prop: string) =>
  rule.nodes.find((n: any) => n.type === 'decl' && n.prop === prop)
const selectors = (rule: any) => String(rule.selector).replace(/\s+/g, ' ').trim()

const baseSel = '.ee-left :deep(.code-card__preview-body .preview-output)'
const baseRules = topRules.filter((r) => selectors(r) === baseSel)
yes(baseRules.length === 1, `顶层恰好一条 base 规则 ${baseSel}（实测 ${baseRules.length}）`)
const base = baseRules[0]

// 正文分支仍由 .mp-body-box 内滚：外层 hidden + 无 !important。
if (base) {
  const overflow = decl(base, 'overflow')
  yes(
    !!overflow && overflow.value === 'hidden' && !overflow.important,
    '.preview-output base 规则是 overflow: hidden 且不带 !important（正文单层滚动的前提）',
  )
}

// B/C/D：--scroll 规则必须顶层、在 base 之后、overflow-y:auto。
const scrollRules = topRules.filter((r) => selectors(r).includes('.preview-output--scroll'))
yes(scrollRules.length === 1, `顶层恰好一条 preview-output--scroll 规则（实测 ${scrollRules.length}）`)
if (scrollRules[0] && base) {
  const rule = scrollRules[0]
  const oy = decl(rule, 'overflow-y')
  yes(!!oy && oy.value === 'auto' && !oy.important, '该规则 overflow-y: auto')
  yes(
    rule.source!.start!.line! > base.source!.start!.line!,
    '该规则位于 base 规则之后（同特异度时靠顺序胜出）',
  )
  yes(
    selectors(rule).includes('.preview-modal__body .preview-output.preview-output--scroll'),
    '放大浮层选择器用 .preview-output.preview-output--scroll 双重类名（特异度压过 base）',
  )
}

// P1：footnotes 限高滚动。
const footBaseSel = '.ee-left :deep(.preview-output .preview-footnotes)'
const footBodySel = '.ee-left :deep(.preview-output .preview-footnotes--with-body)'
const footBase = topRules.filter((r) => selectors(r) === footBaseSel)
const footBody = topRules.filter((r) => selectors(r) === footBodySel)
yes(footBase.length === 1, `顶层恰好一条 .preview-footnotes 规则（实测 ${footBase.length}）`)
yes(footBody.length === 1, `顶层恰好一条 .preview-footnotes--with-body 规则（实测 ${footBody.length}）`)
if (footBody[0] && footBase[0]) {
  const rule = footBody[0]
  const oy = decl(rule, 'overflow-y')
  const mh = decl(rule, 'max-height')
  const flex = decl(rule, 'flex')
  yes(!!oy && oy.value === 'auto', 'with-body 提示区 overflow-y: auto')
  yes(!!mh && /^\d+%$/.test(mh.value), `with-body 提示区 max-height 是百分比（实得 ${mh?.value ?? '缺失'}）`)
  /* flex-shrink 必须为 0：实测 0 1 auto 会被正文框压到 12px（不到一行），
     max-height 只是上限、不保底。 */
  yes(!!flex && /^0\s+0\s+auto$/.test(flex.value), `with-body 提示区 flex: 0 0 auto（实得 ${flex?.value ?? '缺失'}）`)
  yes(
    rule.source!.start!.line! > footBase[0].source!.start!.line!,
    'with-body 规则位于 .preview-footnotes 基础规则之后',
  )
}

/* E. 响应卡最低高度（用户 2026-11-17：矮视口预览只剩一行）。
   卡片是 content-box，min-height 446 时外盒 472：1536×720 / 1280×700 这类
   窗口曾把「编辑器 : 预览」压到 ~130px，文本资源只露两行就到底。
   策略：卡片保底 446px，视口不够高时由 .ee-body 出滚动条，而不是继续压缩
   内容；1499×842（可用 474）仍不滚。
   钉住三点，防止后续重构悄悄退回「压扁」或「没有滚动入口」：
     1. 专属 .code-card 规则恰好一条，min-height ≥ 446 且位于共享规则之后；
     2. 共享三卡片规则仍是 300 兜底（匹配条件卡/步骤卡不跟着变高）；
     3. .ee-body 保持 overflow-y:auto（滚动入口存在）。 */
const codeCardRules = topRules.filter(
  (r) => selectors(r) === '.ee-left :deep(.code-card)' && decl(r, 'min-height'),
)
yes(codeCardRules.length === 1, `顶层恰好一条 .code-card 最小高度规则（实测 ${codeCardRules.length}）`)
const sharedRule = topRules.find((r) =>
  selectors(r).includes('.ee-left :deep(.ee-card)') && selectors(r).includes('.ad-steps-pane'),
)
if (codeCardRules[0]) {
  const mh = decl(codeCardRules[0], 'min-height')
  const px = mh ? Number(String(mh.value).replace('px', '')) : NaN
  yes(Number.isFinite(px) && px >= 446, `.code-card min-height ≥ 446px（实得 ${mh?.value ?? '缺失'}）`)
  yes(
    !!sharedRule && codeCardRules[0].source!.start!.line! > sharedRule.source!.start!.line!,
    '.code-card 规则位于共享三卡片规则之后（同特异度靠顺序胜出）',
  )
}
if (sharedRule) {
  const mh = decl(sharedRule, 'min-height')
  yes(mh?.value === '300px', `共享三卡片规则仍用 300px 兜底（实得 ${mh?.value ?? '缺失'}）`)
}
const eeBodyRules = topRules.filter((r) => selectors(r) === '.ee-body')
const eeBodyOverflow = eeBodyRules[0] ? decl(eeBodyRules[0], 'overflow-y') : undefined
yes(
  eeBodyRules.length === 1 && eeBodyOverflow?.value === 'auto',
  `.ee-body 恰好一条规则且 overflow-y: auto（矮视口滚动入口；实得 ${eeBodyOverflow?.value ?? '缺失'}）`,
)

console.log(`\npreview-error-scroll: ${pass} passed, ${fails} failed`)
if (fails > 0) process.exit(1)
