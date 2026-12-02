/**
 * 图标组件「用了但没 import」守卫 + 实时预览浮层关闭按钮接线守卫。
 *
 * ## 为什么必须有这条守卫（2026-10-22 用户实拍故障）
 * 用户在 5173 打开工作台的「实时预览（放大）」浮层，反馈「放大窗口缺少关闭按钮」。
 * 根因不在 CSS 也不在交互：`ExampleEditor.vue` 模板里写了 `<el-icon><close /></el-icon>`，
 * 但 `@element-plus/icons-vue` 的 import 列表里**没有 `Close`**，而本仓 `main.ts`
 * 只 `app.use(ElementPlus)`、**没有** `app.component()` 全局注册图标。
 * 于是 Vue 只打一条 `[Vue warn]: Failed to resolve component: close` 就把它渲染成空，
 * 按钮仍在 DOM 里但内容为空 —— 用户看到的就是"没有关闭按钮"，而且点不到。
 *
 * 这类故障的可怕之处：`vue-tsc --noEmit` 干净、`npm run build` 成功、控制台只有 warning，
 * 所有自动化关口都是绿的。所以必须用**源码文本判据**把它钉住。
 *
 * ## 判据
 * ① 精确回归：ExampleEditor.vue 的预览浮层里必须有带 `data-testid="preview-modal-close"`
 *    的关闭按钮，且 `Close` 在图标 import 列表里；
 * ② 全仓泛化：每个 `.vue` 模板里出现的「图标标签」（名字命中本地 04 兼容层
 *    的导出名，如 `<close />` / `<full-screen />`）必须在本文件 import 过；
 * ③ 兜底（不依赖 node_modules）：`<el-icon>` 的直接子标签必须是本文件已 import 的组件。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/icon-imports.test.mts
 */

import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join, relative } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
const read = (...p: string[]) => readFileSync(join(root, ...p), 'utf8')

let fails = 0
let checks = 0
function ok(cond: boolean, label: string) {
  checks++
  if (!cond) {
    fails++
    console.error(`✗ ${label}`)
  }
}

// ---------------------------------------------------------------------------
// 工具：扫 src 下所有 .vue；抽 import 名（含 `A as B`、默认导入）；抽模板
// ---------------------------------------------------------------------------
function walkVue(dir: string, out: string[] = []): string[] {
  for (const f of readdirSync(dir)) {
    const p = join(dir, f)
    if (statSync(p).isDirectory()) walkVue(p, out)
    else if (f.endsWith('.vue')) out.push(p)
  }
  return out
}

/** 文件里所有「本地可用的组件名」：具名导入（含 as 别名）+ 默认导入 + defineComponent 常量名 */
function localComponentNames(src: string): Set<string> {
  const names = new Set<string>()
  const named = /import\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['"][^'"]+['"]/gs
  let m: RegExpExecArray | null
  while ((m = named.exec(src))) {
    for (const part of m[1].split(',')) {
      const t = part.trim().replace(/^type\s+/, '')
      if (!t) continue
      const alias = t.split(/\s+as\s+/)
      names.add((alias[1] ?? alias[0]).trim())
    }
  }
  // `import Foo from '...'` / `import Foo, { ... } from '...'`
  const def = /import\s+([A-Z][\w]*)\s*(?:,|from)\s*['"]/g
  while ((m = def.exec(src))) names.add(m[1])
  // 同文件里的 `const KvTable = defineComponent({...})` 一类本地组件
  const local = /const\s+([A-Z][\w]*)\s*=\s*defineComponent\s*\(/g
  while ((m = local.exec(src))) names.add(m[1])
  return names
}

function templateOf(src: string): string {
  const start = src.indexOf('<template')
  if (start < 0) return ''
  const end = src.lastIndexOf('</template>')
  const tpl = end < 0 ? src.slice(start) : src.slice(start, end + '</template>'.length)
  // 先剥掉 HTML 注释：注释里的示例标签不参与编译，拿它当"用了没 import"是误报
  // （审计实证：有人在 .vue 里留一行 `<!-- <el-icon><Close /></el-icon> -->` 就会假红）。
  return tpl.replace(/<!--[\s\S]*?-->/g, '')
}

/** `<close />`、`<full-screen>`、`<Close>` → 候选组件名（原样 / kebab→Pascal / 首字母大写） */
function componentCandidates(tag: string): string[] {
  const camel = tag.replace(/-([a-z])/g, (_, c: string) => c.toUpperCase())
  const pascal = tag.charAt(0).toUpperCase() + tag.slice(1)
  const pascalCamel = camel.charAt(0).toUpperCase() + camel.slice(1)
  return [...new Set([tag, camel, pascal, pascalCamel])]
}

// 原生标签（含 HTML 里合法但少见的那些）：出现时跳过，避免误判
const NATIVE = new Set(
  (
    'div span p a ul ol li img button input textarea select option optgroup label table thead tbody tfoot ' +
    'tr th td colgroup col caption form h1 h2 h3 h4 h5 h6 hr br b i u s em strong small big code pre kbd ' +
    'sub sup section article header footer nav main aside canvas svg path circle rect line polyline polygon ' +
    'ellipse g defs use symbol clipPath mask pattern linearGradient radialGradient stop text tspan ' +
    'iframe video audio source track picture figure figcaption blockquote dl dt dd fieldset legend details ' +
    'summary dialog template slot transition transition-group keep-alive teleport suspense component ' +
    'router-view router-link object embed param map area base link meta style title script noscript wbr abbr ' +
    'address cite q dfn mark ruby rt rp time var samp output progress meter datalist optgroup'
  ).split(/\s+/),
)

// ---------------------------------------------------------------------------
// ① 精确回归：ExampleEditor 预览浮层的关闭按钮
// ---------------------------------------------------------------------------
const EXAMPLE = join('src', 'components', 'workbench', 'ExampleEditor.vue')
const example = read(EXAMPLE)

function sliceOrFail(src: string, from: string, to: string, label: string): string {
  const i = src.indexOf(from)
  ok(i >= 0, `前置：源码里还找得到「${label}」的起点 ${JSON.stringify(from)}`)
  if (i < 0) return ''
  const j = src.indexOf(to, i + from.length)
  ok(j >= 0, `前置：源码里还找得到「${label}」的终点 ${JSON.stringify(to)}`)
  return j < 0 ? src.slice(i) : src.slice(i, j + to.length)
}

// 取 import 语句本身：从上一个 `import {` 到 `from '@/components/icons'`
// 2026-11-07：图标源从 @element-plus/icons-vue 切到 04 兼容层 @/components/icons，
// 契约不变——「模板里用到的图标必须在同一文件 import」仍然是这条守卫的核心。
const iconFromIdx = example.indexOf("from '@/components/icons'")
ok(iconFromIdx > 0, "前置：ExampleEditor 里还有 from '@/components/icons' 这条 import")
const iconImportStart = iconFromIdx > 0 ? example.lastIndexOf('import {', iconFromIdx) : -1
ok(iconImportStart >= 0, '前置：图标 import 语句是具名导入（import { ... }）')
const iconImportStmt = iconImportStart >= 0 && iconFromIdx > iconImportStart
  ? example.slice(iconImportStart, iconFromIdx)
  : ''
ok(iconImportStmt.length > 0, '前置：取到了 ExampleEditor 的图标 import 语句全文')
ok(
  /[{,]\s*Close\s*[,}]/.test(iconImportStmt),
  '① 回归：ExampleEditor 的图标 import 列表里必须含 Close（否则 <close /> 渲染成空 → 关闭按钮不可见）',
)

const modalHead = sliceOrFail(example, 'class="preview-modal__head"', '</div>', '预览浮层标题栏')
ok(
  /data-testid="preview-modal-close"/.test(modalHead),
  '① 回归：预览浮层标题栏里必须有 data-testid="preview-modal-close" 的关闭按钮',
)
ok(/@click="previewZoomed = false"/.test(modalHead), '① 回归：关闭按钮点击必须把 previewZoomed 置 false')
ok(/<el-icon>\s*<close\s*\/>/.test(modalHead), '① 回归：关闭按钮里仍渲染 <close /> 图标（而非被删成空按钮）')

// 按钮必须是真 <button> 且没被 disabled —— 审计变异 M-H/M-N 就是靠这两条逃逸的
const closeBtn = sliceOrFail(modalHead, '<button', '</button>', '关闭按钮元素')
// 审计指出原写法 `/^<button[\s>]/` 是**永真**的（closeBtn 本身就从字面量 '<button' 切出来），
// 改成看收尾标签 + 反证没有 role="button"，这两条才真的挡得住 "button 被换成 span"。
// （原「以 </button> 收尾」那条本身永真：closeBtn 就是从 '<button' 切到 '</button>' 的。
//  真正的拦截力来自下面的 !role="button" / !disabled 与 modalHead 里的闭合检查。）
ok(/<\/button>/.test(modalHead), '① 回归：标题栏里必须有正常闭合的 </button>（span/div 冒充会被 !role 那条挡）')
ok(!/role="button"/.test(closeBtn), '① 回归：关闭按钮不能退化成 role="button" 的自造按钮（键盘/读屏语义不同）')
ok(!/\sdisabled(?:\s|=|>)/.test(closeBtn), '① 回归：关闭按钮不能被 disabled（存在但点不动 = 假修复）')

// 关闭按钮必须有可见的点击区（图标是它唯一内容，0 尺寸就等于没有按钮）
const closeCss = sliceOrFail(example, '.preview-modal__close {', '}', '关闭按钮样式')
ok(/width:\s*2[0-9]px/.test(closeCss), '① 回归：关闭按钮必须有 ≥20px 的显式宽（不能靠图标撑）')
ok(/height:\s*2[0-9]px/.test(closeCss), '① 回归：关闭按钮必须有 ≥20px 的显式高（不能靠图标撑）')
ok(/align-items:\s*center/.test(closeCss), '① 回归：关闭按钮图标要垂直居中（否则 26px 方框里图标贴顶）')
ok(/justify-content:\s*center/.test(closeCss), '① 回归：关闭按钮图标要水平居中')

// 键盘：Esc 监听必须真的挂在 window 上（审计变异 M-C 删掉 addEventListener 后曾全绿）
ok(
  /window\.addEventListener\('keydown',\s*onKeyDown\)/.test(example),
  "① 回归：onMounted 里必须 window.addEventListener('keydown', onKeyDown)（否则 Esc 分支是死代码）",
)
ok(
  /window\.removeEventListener\('keydown',\s*onKeyDown\)/.test(example),
  "① 回归：onBeforeUnmount 里必须移除 keydown 监听（否则卸载后仍拦 Esc）",
)

// a11y：浮层是 role="dialog"，要 aria-modal + 可聚焦容器 + 焦点进出
const modalTag = sliceOrFail(example, 'class="preview-modal"', '>', '浮层根节点属性')
ok(/role="dialog"/.test(modalTag), '① 回归：浮层根节点必须 role="dialog"')
ok(/aria-modal="true"/.test(modalTag), '① 回归：浮层根节点必须 aria-modal="true"（读屏据此判断模态）')
ok(/tabindex="-1"/.test(modalTag), '① 回归：浮层根节点必须 tabindex="-1"（打开后焦点要能进来）')
ok(/ref="previewModalRef"/.test(modalTag), '① 回归：浮层根节点必须挂 previewModalRef（焦点管理用）')
ok(
  /watch\(previewZoomed[\s\S]{0,400}?previewModalRef\.value\?\.focus\(\)/.test(example),
  '① 回归：previewZoomed 变 true 时要把焦点移进浮层',
)
ok(
  /watch\(previewZoomed[\s\S]{0,600}?previewZoomBtnRef\.value\?\.\$el\?\.focus\?\.\(\)/.test(example),
  '① 回归：浮层关闭后要把焦点还给「放大预览」按钮（否则焦点掉到 body）',
)

// ---------------------------------------------------------------------------
// ①-b 行为断言：把 onKeyDown 从 .vue 里抽出来真跑（文本断言挡不住 7 个逃逸变异）
// ---------------------------------------------------------------------------
// 审计实证：只断言"函数里有 Escape 字样 + 有 previewZoomed.value = false"时，
// 下列变异全部绿着逃逸 —— 条件取反、Esc 分支挪到 `if (!isSave) return` 之后、
// 分支里加 e.preventDefault()。所以这里改成**执行**这段源码。
const keydownSrc = sliceOrFail(example, 'function onKeyDown(e: KeyboardEvent)', '\n}', 'onKeyDown 函数')
const kdBodyStart = keydownSrc.indexOf('{')
const kdBodyEnd = keydownSrc.lastIndexOf('}')
ok(kdBodyStart > 0 && kdBodyEnd > kdBodyStart, '前置：取到了 onKeyDown 的函数体（花括号成对）')
const kdBody = keydownSrc.slice(kdBodyStart + 1, kdBodyEnd)

const SCENARIOS: Scenario[] = [
  {
    label: 'Esc + 浮层开着 + 上方没有 EP 弹层 → 关浮层，不抢 preventDefault、不触发保存',
    key: 'Escape', zoomed: true, dialogAbove: false,
    want: { zoomed: false, save: 0, prevent: 0 },
  },
  {
    label: 'Esc + 浮层开着 + 上面压着 EP 弹层 → 礼让，浮层保持打开（不许一次关两层）',
    key: 'Escape', zoomed: true, dialogAbove: true,
    want: { zoomed: true, save: 0, prevent: 0 },
  },
  {
    label: 'Esc + 浮层没开 → 完全无副作用（不能顺手 preventDefault 掉别处的 Esc）',
    key: 'Escape', zoomed: false, dialogAbove: false,
    want: { zoomed: false, save: 0, prevent: 0 },
  },
  {
    label: '⌘S + 浮层开着 → 照常保存，浮层不关（Esc 分支不能吞掉保存快捷键）',
    key: 's', meta: true, zoomed: true, dialogAbove: false,
    want: { zoomed: true, save: 1, prevent: 1 },
  },
  {
    label: 'Ctrl+S + 浮层没开 → 照常保存',
    key: 's', ctrl: true, zoomed: false, dialogAbove: false,
    want: { zoomed: false, save: 1, prevent: 1 },
  },
]

for (const sc of SCENARIOS) {
  let got: { zoomed: boolean; save: number; prevent: number }
  try {
    got = runOnKeyDown(sc)
  } catch (err) {
    ok(false, `①-b ${sc.label} —— onKeyDown 函数体无法执行（可能混进了 TS 语法）：${String(err)}`)
    continue
  }
  ok(got.zoomed === sc.want.zoomed, `①-b ${sc.label}：previewZoomed 期望 ${sc.want.zoomed}，实得 ${got.zoomed}`)
  ok(got.save === sc.want.save, `①-b ${sc.label}：onSave 调用次数期望 ${sc.want.save}，实得 ${got.save}`)
  ok(got.prevent === sc.want.prevent, `①-b ${sc.label}：preventDefault 次数期望 ${sc.want.prevent}，实得 ${got.prevent}`)
}

// 礼让逻辑本身：必须查 .el-overlay 的**可见性 + 层级**，不能退化成"存在就礼让"
const aboveFn = sliceOrFail(example, 'function elDialogLayerAbovePreview()', '\n}', 'elDialogLayerAbovePreview 函数')
ok(/querySelectorAll<HTMLElement>\('\.el-overlay'\)/.test(aboveFn), "①-b 礼让判据必须遍历 .el-overlay")
// 收紧成 `> 0`：审计实测写成 `>= 0` 也能匹配原正则（子串断言），可见性过滤被抹掉仍全绿。
ok(
  /getClientRects\(\)\.length\s*>\s*0/.test(aboveFn),
  '①-b 礼让判据必须排除 display:none 的残留 overlay（判据须是 getClientRects().length > 0）',
)
ok(/zIndex/.test(aboveFn), '①-b 礼让判据必须比较 z-index（否则浮层下面的 dialog 会吃掉 Esc → 按 Esc 像没反应）')
// 阈值来源：必须取浮层遮罩自身的 computed z-index（写死 0 就等于"任何弹层都礼让"，审计 MU3）
ok(
  /getComputedStyle\(previewModalRef\.value\?\.parentElement \?\? document\.body\)\.zIndex/.test(aboveFn),
  '①-b 基准 z 必须取浮层遮罩自身的 computed z-index',
)
ok(
  /const base = Number\.isFinite\(maskZ\) \? maskZ : 3000/.test(aboveFn),
  '①-b 基准 z 取不到时必须回退 3000（不能回退 0，那会让任何弹层都算"压在上面"）',
)
ok(
  /anyOverlayAbove\(visibleZs, base\)/.test(aboveFn),
  '①-b 必须把"可见弹层 z 列表 + 基准 z"交给 anyOverlayAbove 判（不许内联另一套判据）',
)

// ---------------------------------------------------------------------------
// ①-c 真值表：礼让判据与焦点方向必须**执行**验证（审计实测 MU1/2/3/5/6 曾全绿逃逸）
// ---------------------------------------------------------------------------
// 审计实证：只做子串断言时，`return false`（恒不礼让）、`z >= 0`（恒礼让）、
// `const base = 0`（阈值写死）、`if (!open)`（焦点方向反了）、
// `getClientRects().length === 0 → return true`（可见性判据反转）全部逃逸。
const pureSrc = sliceOrFail(example, 'function anyOverlayAbove(', '\n}', 'anyOverlayAbove 纯函数')
const pureBody = pureSrc.slice(pureSrc.indexOf('{') + 1, pureSrc.lastIndexOf('}'))
ok(pureBody.trim().length > 0, '前置：取到了 anyOverlayAbove 的函数体')

function runAnyOverlayAbove(zs: number[], base: number): boolean {
  const fn = new Function('visibleZs', 'baseZ', pureBody)
  return Boolean(fn(zs, base))
}

const ABOVE_CASES: Array<[string, number[], number, boolean]> = [
  ['可见弹层 3001 压在浮层 3000 上 → 礼让', [3001], 3000, true],
  ['EP 现状 2025 < 浮层 3000 → 不礼让（浮层是最上层，Esc 该关浮层）', [2025], 3000, false],
  ['z 恰好等于浮层 → 不算压在上面', [3000], 3000, false],
  ['没有可见弹层 → 不礼让', [], 3000, false],
  ['多个弹层，只要有一个更高就礼让', [2025, 4000], 3000, true],
  ['z-index 为 auto（NaN）→ 不礼让（不能当成 0 或 Infinity）', [Number.NaN], 3000, false],
]
for (const [label, zs, base, want] of ABOVE_CASES) {
  let got: boolean
  try {
    got = runAnyOverlayAbove(zs, base)
  } catch (err) {
    ok(false, `①-c ${label} —— anyOverlayAbove 无法执行：${String(err)}`)
    continue
  }
  ok(got === want, `①-c ${label}：期望 ${want}，实得 ${got}`)
}

// 焦点方向：必须是"打开→进浮层、关闭→回按钮"，写反了读屏体验正好相反
const focusWatch = sliceOrFail(example, 'watch(previewZoomed', '})', 'previewZoomed 焦点 watch')
ok(
  /if \(open\)[\s\S]{0,120}?previewModalRef\.value\?\.focus\(\)/.test(focusWatch),
  '①-c 打开浮层时必须把焦点移进浮层（if (open) → previewModalRef.focus）',
)
ok(
  /else[\s\S]{0,120}?previewZoomBtnRef\.value\?\.\$el\?\.focus\?\.\(\)/.test(focusWatch),
  '①-c 关闭浮层时必须把焦点还给放大按钮（else → previewZoomBtnRef.$el.focus）',
)
ok(
  /await nextTick\(\)/.test(focusWatch),
  '①-c 焦点操作必须等 nextTick（浮层是 v-if，同步时 ref 还是 null）',
)

type Scenario = {
  label: string
  key: string
  meta?: boolean
  ctrl?: boolean
  zoomed: boolean
  dialogAbove?: boolean
  want: { zoomed: boolean; save: number; prevent: number }
}

function runOnKeyDown(sc: Scenario): { zoomed: boolean; save: number; prevent: number } {
  // TS 的类型标注只出现在签名里（已被切掉）；若将来函数体里加了 `as Xxx` 之类，
  // new Function 会抛 —— 那是**故意的**：让守卫以"构造失败"暴露，而不是静默变绿。
  const fn = new Function(
    'e', 'previewZoomed', 'saving', 'hasUnsavedChanges', 'onSave', 'elDialogLayerAbovePreview',
    kdBody,
  )
  const zoomRef = { value: sc.zoomed }
  let save = 0
  let prevent = 0
  const ev = {
    key: sc.key,
    metaKey: !!sc.meta,
    ctrlKey: !!sc.ctrl,
    preventDefault: () => { prevent++ },
  }
  fn(
    ev,
    zoomRef,
    { value: false },          // saving
    () => true,                // hasUnsavedChanges：恒为脏，确保 ⌘S 真的走到 onSave
    () => { save++ },          // onSave
    () => !!sc.dialogAbove,    // elDialogLayerAbovePreview
  )
  return { zoomed: zoomRef.value, save, prevent }
}

// ---------------------------------------------------------------------------
// ② 全仓泛化：模板里的图标标签必须 import
// ---------------------------------------------------------------------------
/**
 * 图标名真源：@/components/icons/index.ts 的 `export const Name = make('name')`。
 * 不再依赖 @element-plus/icons-vue 的 ESM 产物——04 图标是自有资产，
 * 真源必须在本仓，而不是在即将被移除的依赖里。
 */
function iconNamesFromCompat(): Set<string> | null {
  const p = join(root, 'src', 'components', 'icons', 'index.ts')
  if (!existsSync(p)) return null
  const s = readFileSync(p, 'utf8')
  const names = new Set<string>()
  const re = /export\s+const\s+([A-Z][\w]*)\s*=\s*make\s*\(/g
  let m: RegExpExecArray | null
  while ((m = re.exec(s))) names.add(m[1])
  return names.size > 0 ? names : null
}

const iconNames = iconNamesFromCompat()
console.log(`  · 04 图标兼容层导出 ${iconNames ? iconNames.size : 0} 个${iconNames ? '' : '（未找到 index.ts，降级为 el-icon 子标签扫描）'}`)

// 失效守卫：切到 04 之后，src 里不应再有元素级图标库依赖。
// 允许测试/文档提到包名；只扫 .vue（真正会渲染的地方）。
for (const file of walkVue(join(root, 'src'))) {
  const rel = relative(root, file)
  const src = readFileSync(file, 'utf8')
  ok(
    !/from\s+['"]@element-plus\/icons-vue['"]/.test(src),
    `② ${rel}：仍从 @element-plus/icons-vue 导入图标（04 迁移后必须走 @/components/icons）`,
  )
}

const vueFiles = walkVue(join(root, 'src'))
let iconTagHits = 0
let elIconChildHits = 0

for (const file of vueFiles) {
  const rel = relative(root, file)
  const src = readFileSync(file, 'utf8')
  const tpl = templateOf(src)
  if (!tpl) continue
  const local = localComponentNames(src)

  // ②-a 命中图标导出名的标签（不论是否包在 el-icon 里）
  if (iconNames) {
    const tagRe = /<([A-Za-z][\w.-]*)/g
    let m: RegExpExecArray | null
    const seen = new Set<string>()
    while ((m = tagRe.exec(tpl))) {
      const tag = m[1]
      if (NATIVE.has(tag) || tag.startsWith('el-')) continue
      const cands = componentCandidates(tag)
      // 只有当"它确实是个图标名"时才管：否则 <foo-bar> 这类自定义组件不归本条管
      const asIcon = cands.find((c) => iconNames.has(c))
      if (!asIcon) continue
      if (seen.has(asIcon)) continue
      seen.add(asIcon)
      iconTagHits++
      ok(
        local.has(asIcon),
        `② ${rel}：模板用了图标 <${tag}>（解析为 ${asIcon}）却没 import —— Vue 会渲染成空元素`,
      )
    }
  }

  // ②-b 兜底：<el-icon> 的直接子标签必须已 import（不依赖图标包是否存在）
  const elIconRe = /<el-icon[^>]*>\s*<([a-zA-Z][\w-]*)/g
  let m2: RegExpExecArray | null
  while ((m2 = elIconRe.exec(tpl))) {
    const tag = m2[1]
    if (NATIVE.has(tag)) continue
    const cands = componentCandidates(tag)
    if (cands.some((c) => local.has(c))) continue
    elIconChildHits++
    ok(false, `② ${rel}：<el-icon> 子组件 <${tag}> 未 import（会渲染成空 → 图标不可见）`)
  }
}

ok(vueFiles.length >= 40, `前置：扫到了全部 .vue（实得 ${vueFiles.length} 个，>=40 说明没扫空）`)
ok(iconTagHits > 0, `前置：全仓确实识别到了图标标签（实得 ${iconTagHits} 处，否则第 ② 条永真）`)
console.log(`  · 扫过 ${vueFiles.length} 个 .vue，命中图标标签 ${iconTagHits} 处、el-icon 子标签兜底 ${elIconChildHits} 处违规`)

// ---------------------------------------------------------------------------
if (fails) {
  console.error(`\n✗ icon-imports: ${fails}/${checks} 条断言失败`)
  process.exit(1)
}
console.log(`✓ icon-imports: ${checks} 条断言全过`)
