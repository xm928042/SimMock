/**
 * 共享 HTTP 请求页签守卫（2026-11-18）。
 *
 * 判据读源码形状，因为组件本身是 Vue SFC、没有可直接 import 的运行时导出：
 * 确保 trc/op 两个调用方共用同一个 DOM/键盘/徽标方案，避免再次长出第二套。
 * 跑法：cd frontend && node --experimental-strip-types scripts/http-tabs-shape.test.mts
 */
import { readFileSync } from 'node:fs'

const SRC = readFileSync(new URL('../src/components/common/HttpTabs.vue', import.meta.url), 'utf8')
let pass = 0, fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const tpl = SRC.slice(0, SRC.indexOf('<script setup'))
const code = SRC.slice(SRC.indexOf('<script setup'))
const css = SRC.slice(SRC.indexOf('<style scoped>'))

yes(SRC.length > 0, '共享 HttpTabs.vue 存在')

// 1) props / emits
for (const prop of ['modelValue', 'tabs', 'idPrefix', 'ariaLabel', 'ariaLabelProp']) {
  yes(new RegExp(`\\b${prop}\\b`).test(code), `props 含 ${prop}`)
}
yes(/defineEmits[\s\S]*?update:modelValue/.test(code), 'emit update:modelValue')

// 2) ARIA 与 DOM id 契约
yes(/role="tablist"/.test(tpl), 'tablist 语义')
yes(/role="tab"/.test(tpl), 'tab 语义')
yes(/:aria-selected=/.test(tpl), 'aria-selected 跟随选中态')
yes(/:aria-controls=/.test(tpl), 'aria-controls 指向 pane')
yes(!/role="tabpanel"/.test(tpl), '组件不生成 pane，tabpanel 仍由调用方负责')
yes(/id="`\$\{prefix\}-tab-\$\{tab\.key\}`"/.test(tpl), 'tab id 由前缀派生')

// 3) 键盘路径
yes(/@click=/.test(tpl) && /@keydown=/.test(tpl), '页签有点击与键盘事件')
for (const key of ['ArrowRight', 'ArrowLeft', 'Home', 'End']) {
  yes(code.includes(key), `键盘处理 ${key}`)
}
yes(/nextTick\(\(\) => document\.getElementById[\s\S]*?\.focus\(\)\)/.test(code),
    '键盘切换后 nextTick 聚焦新 tab id')

// 4) 下划线方案：挂在 label 文字 span 上，宽度天然等于文字宽。
// 按钮里的计数徽标即使 is-blank 隐藏也占 20px + gap 6px，按按钮宽度画线会拖出 26px；
// 菜单 el-tabs 的 active-bar 只按 label 文字算，所以下划线必须跟随 label 而非按钮。
const tabRule = /\.htt-tab\s*\{([\s\S]*?)\}/.exec(css)?.[1] ?? ''
yes(/border-bottom:\s*2px\s*solid\s*transparent/.test(tabRule),
    '页签留 2px 透明下边框（选中/未选中高度一致）')
yes(/<span class="htt-tab-label">\{\{ tab\.label \}\}<\/span>/.test(tpl),
    '页签文字单独包在 htt-tab-label 内（徽标不参与下划线宽度）')
yes(/\.htt-tab-label\s*\{[^}]*display:\s*inline-flex/.test(css)
    && /\.htt-tab-label\s*\{[^}]*align-self:\s*stretch/.test(css)
    && /\.htt-tab-label\s*\{[^}]*position:\s*relative/.test(css),
    'label 撑满按钮内容盒高度并作为下划线定位基准（线下不悬空）')
yes(/\.htt-tab\.is-on \.htt-tab-label::after\s*\{[^}]*left:\s*0[^}]*right:\s*0/.test(css),
    '下划线左右贴 label（与文字等宽）')
yes(/\.htt-tab\.is-on \.htt-tab-label::after\s*\{[^}]*background:\s*var\(--code-tok-key\)/.test(css),
    '下划线用主题 token')
yes(/\.htt-tab\.is-on \.htt-tab-label::after\s*\{[^}]*bottom:\s*-8px/.test(css),
    '下划线贴按钮底部（与分隔线对齐）')
yes(!/\.htt-tab\.is-on\s*\{[^}]*background-image:\s*linear-gradient/.test(css),
    '不再按整按钮宽度画背景图下划线')

// 5) 徽标始终渲染
yes(/:class="\[[^\]]*\$\{prefix\}-tab-n/.test(tpl), '徽标始终渲染')
yes(/is-blank/.test(tpl), '无计数时挂 is-blank 收紧徽标')
yes(!/v-if="tab\.count"/.test(tpl), '不存在 v-if="tab.count"（0 不应消失）')

// 6) 2026-11-18 用户裁决：Body 页签后的「已设置正文」蓝点没有信息价值，移除。
//    这条钉住移除本身——把 dot/tab.dot/body-dot 加回来会红。
yes(!/body-dot|tab\.dot\b/.test(tpl) && !/\.htt-body-dot|\.trc-body-dot|\.op-body-dot/.test(css),
    '页签条不渲染「正文已设置」蓝点')

// 7) 类名与视觉规则必须对得上。只检查 .htt-* 字符串会放过「模板输出 trc/op、
//    CSS 只写 htt」的假绿：scoped 样式按模板真实 class 命中，脱节会让视觉全失效。
for (const cls of ['tabs', 'tab', 'tab-n', 'tab-err']) {
  yes(tpl.includes(`htt-${cls}`), `模板挂 htt-${cls} 稳定类`)
}
for (const prefix of ['trc', 'op']) {
  const visited = new Set<string>()
  for (const cls of ['tabs', 'tab', 'tab-n', 'tab-err']) {
    const pattern = new RegExp(`\\.${prefix}-${cls}(?=[\\s,{:.])`)
    yes(
      pattern.test(css) || visited.has(cls),
      `${prefix}-${cls} 有命中真实模板 class 的视觉规则`,
    )
    if (pattern.test(css)) visited.add(cls)
  }
}
yes(/\.trc-tab\.is-on[^{]*\{[^}]*color:\s*var\(--code-tok-key\)/.test(css)
    && /\.op-tab\.is-on[^{]*\{[^}]*color:\s*var\(--code-tok-key\)/.test(css),
    'trc/op 选中态保留主题字色（下划线由 htt-tab-label 统一承担）')
// 无计数时徽标零宽不占位（文字在按钮底块里居中）；有计数时 max-width 过渡展开，
// 勾选/取消不再瞬移 tab 名。间距必须用 margin：flex gap 在零宽徽标上仍占 6px。
yes(/\.htt-tab-n\.is-blank[^{]*\{[^}]*max-width:\s*0/.test(css)
    && !/\.htt-tab-n\.is-blank[^{]*\{[^}]*visibility:/.test(css)
    && !/\.htt-tab-n\.is-blank[^{]*\{[^}]*display:\s*none/.test(css),
    '空徽标零宽不占位（无计数时文字居中）')
yes(/\.htt-tab-n\s*\{[^}]*transition:[^}]*max-width/.test(css),
    '徽标宽度可过渡（勾选/取消不跳闪）')
yes(/\.htt-tab\s*\{[^}]*gap:\s*0/.test(css) && /\.htt-tab-n\s*\{[^}]*margin-left:/.test(css),
    '徽标间距用 margin 而非 flex gap（零宽时不留空隙）')
yes(/\.trc-tab-n\.is-blank[^{]*\{[^}]*max-width:\s*0/.test(css)
    && /\.op-tab-n\.is-blank[^{]*\{[^}]*max-width:\s*0/.test(css),
    'trc/op 空徽标同样零宽不占位')
yes(/prefix/.test(code) && /trc/.test(SRC) && /op/.test(SRC),
    '保留 trc/op 两类前缀的兼容契约')

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
