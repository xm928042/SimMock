/**
 * 「试一试」请求卡的**源码形状**断言（components/workbench/TryRequestCard.vue）。
 *
 * 为什么需要这份文件：2026-10-12 对抗审计用一个本地 echo server 三分钟复现了
 * 「只把方法从 GET 改成 POST，测试发送发出去的还是 GET」—— 根因是方法 <select>
 * 只有 v-model 没挂 @change，而 v-model 只改本地草稿、不上报父组件。
 * 这类**接线错误**：
 *   - 纯函数测试看不见（它不碰 .vue）
 *   - vue-tsc 不管事件绑定
 *   - 源码字符串断言是仓库里唯一能抓住它的手段（无 jsdom / SFC 编译链）
 * 同一条理由还覆盖插槽名拼错、scoped 类名拼错（那两类是静默失效：样式不报错，
 * 只是掉回浏览器默认白底黑字）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/try-request-card-shape.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（4 组 / 30 条）============================
 *   1) 每个 v-model 控件都有上报路径（10）★ 就是抓 method 漏 @change 的那条
 *   2) 四个插槽名与 CodeTemplateCard 对得上（5）
 *   3) 模板用到的 trc-* 类都有 CSS 规则，且没有死规则（3）
 *   4) 关键文案/钩子没被误删（12）
 *   5) 视觉修复的 CSS 值（12）★ 防「改回去了没人拦」
 *
 * 各组条数改断言时同步改这两处。
 * ===========================================================================
 */
import { readFileSync } from 'node:fs'

const SRC = readFileSync(new URL('../src/components/workbench/TryRequestCard.vue', import.meta.url), 'utf8')
const CARD = readFileSync(new URL('../src/components/workbench/CodeTemplateCard.vue', import.meta.url), 'utf8')
const RUNNER = readFileSync(new URL('../src/components/workbench/TryRunner.vue', import.meta.url), 'utf8')
/** 文案已迁到目录：模板断言「用了哪个 key」，目录断言「那个 key 说的还是这句话」 */
const TRY_ZH = readFileSync(new URL('../src/locales/zh-CN/try.ts', import.meta.url), 'utf8')

/** 剥掉 <!-- --> 注释：判据扫模板，注释里的示例代码不算 */
function stripComments(s: string): string {
  return s.replace(/<!--[\s\S]*?-->/g, '')
}
const TPL = stripComments(SRC.slice(0, SRC.indexOf('<script setup')))

let fails = 0
let pass = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) { console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`); fails++ }
  else { pass++; console.log(`✓ ${label}`) }
}

console.log('\n== 1) 每个 v-model 控件都有上报路径（10 条）==')
{
  // 抓到的方法漏 @change：模板里 v-model 绑到 local.* 的控件，必须自带 @input /
  // @change，或者 value 交给具名处理器（onHeadersInput / onQueryRows / applyExpand）。
  const controls = [...TPL.matchAll(/<(select|input|textarea)\b[^>]*>/g)].map((m) => m[0])
  // 第 50 轮：Body 支持四分类后多了一个 raw 子类型 <select>（6 → 7）。
  yes(controls.length === 7, `卡片里共有 7 个原生控件（实际 ${controls.length}）`)

  // 7 个控件里 4 个绑 local.*（方法/路径/客户端 IP/body），另三个绑局部态：
  // headers 绑 headersText、放大编辑框绑 expandText、raw 子类型绑 bodyRawType，
  // 各有具名处理器。
  yes(
    /<select[^>]*v-model="bodyRawType"[^>]*@change="applyBodyToCtx"/.test(TPL),
    '★raw 子类型 select 有 @change 上报（否则切 json/xml 不生效）',
  )
  const bound = controls.filter((c) => /v-model="local\./.test(c))
  eq(bound.length, 4, '4 个控件 v-model 到 local.*（方法/路径/客户端 IP/body）')

  const silent = bound.filter((c) => !/@(input|change)=/.test(c))
  eq(silent, [], '★没有任何 local.* 控件是光秃秃的 v-model（每个都必须能上报父组件）')

  yes(/<textarea[^>]*v-model="headersText"[^>]*@input="onHeadersInput"/.test(TPL),
     'headers textarea 走 onHeadersInput')
  yes(/<textarea[^>]*v-model="expandText"/.test(TPL) && SRC.includes('function applyExpand'),
     '放大编辑 textarea 走 applyExpand')

  // 逐个钉住，别让上面那条被"控件数量变了"绕过
  yes(/<select[^>]*v-model="local\.method"[^>]*@change="commit"/.test(TPL),
     '★方法 select 挂 @change="commit"（漏了它：只改方法时发出去的是旧方法）')
  yes(/<input[^>]*v-model="local\.path"[^>]*@input="commit"/.test(TPL), '路径 input 挂 @input="commit"')
  yes(/<input[^>]*v-model="local\.client_ip"[^>]*@input="commit"/.test(TPL), '客户端 IP input 挂 @input="commit"')
  yes(/<textarea[^>]*v-model="local\.body"[^>]*@input="commit"/.test(TPL), 'body textarea 挂 @input="commit"')

  const handlers = [...SRC.matchAll(/function (on\w+|applyExpand|commit)\(/g)].map((m) => m[1])
  yes(handlers.includes('onHeadersInput') && handlers.includes('onQueryRows'),
     'headers / query 各有具名处理器（onHeadersInput / onQueryRows）')
}

console.log('\n== 2) 四个插槽名与 CodeTemplateCard 对得上（5 条）==')
{
  // 插槽名写错是静默失效：内容不渲染，也没有任何报错
  for (const slot of ['top', 'format', 'actions', 'editor']) {
    yes(TPL.includes(`<template #${slot}>`) && CARD.includes(`name="${slot}"`),
      `#${slot} 插槽：卡片用了，CodeTemplateCard 也提供了`)
  }
  yes(!TPL.includes('#preview'), '卡片没有用 #preview（响应结果按设计留在卡外亮色区）')
}

console.log('\n== 3) trc-* 类都有 CSS，且没有死规则（3 条）==')
{
  const CSS = SRC.slice(SRC.indexOf('<style scoped>'))
  const used = new Set([...TPL.matchAll(/class="([^"]+)"/g)]
    .flatMap((m) => m[1].split(/\s+/))
    .filter((c) => c.startsWith('trc-')))
  const defined = new Set([...CSS.matchAll(/\.(trc-[a-z0-9-]+)/g)].map((m) => m[1]))
  // trc-path-input 是钩子类：样式由 `.trc-path-field > .trc-native-input` 命中，
  // 它自己没有规则，这是有意的（见下面死规则那条）。
  const missing = [...used].filter((c) => !defined.has(c) && c !== 'trc-path-input')
  eq(missing, [], `模板用到的 ${used.size} 个 trc-* 类全都有 CSS 规则（除钩子类 trc-path-input）`)
  const dead = [...defined].filter((c) => !used.has(c))
  // trc-path-input 是有意的钩子类（CSS 里以 .trc-path-field > .trc-native-input 命中），
  // 其余死规则说明改版留下了没人用的样式
  eq(dead.filter((c) => c !== 'trc-path-input'), [],
    '没有死规则（改版删掉模板后没删样式的会在这里红）')
  yes(!/op-code-input\s*\{/.test(CSS), '本组件没有自带 .op-code-input 定义（用 theme.css 全局那一份）')
}

console.log('\n== 4) 关键文案与钩子没被误删（12 条）==')
{
  yes(TPL.includes("t('try.send')") && TRY_ZH.includes("send: '测试发送'"),
      '卡内第一行有「测试发送」按钮')
  yes(TPL.includes("t('try.methodAria')") && TRY_ZH.includes("methodAria: '请求方法'"),
      '方法有 aria-label')
  yes(TPL.includes("t('try.pathAria')") && TRY_ZH.includes("pathAria: '请求路径'"),
      '路径有 aria-label')
  yes(TPL.includes("t('try.clientIp')") && TRY_ZH.includes("clientIp: '客户端 IP'"),
      '客户端 IP 有 aria-label')
  yes(TPL.includes('role="tablist"') && TPL.includes('role="tab"'), '页签条有 tablist/tab 语义')
  yes(TPL.includes('role="tabpanel"'), '面板有 tabpanel 语义')
  yes(TPL.includes(':tabindex="activeTab === tab.key ? 0 : -1"'), '页签 roving tabindex')
  yes(TPL.includes('@keydown="onTabKeydown"'), '页签有方向键处理')
  yes(TPL.includes('id="pathEcho"') || TPL.includes('class="trc-echo"'), 'path_params 只读回显还在')
  yes(TPL.includes("t('try.echoExtracted')") && TRY_ZH.includes("echoExtracted: '由路径提取 · 只读'"),
      '回显标注「只读」（不让人以为能改）')
  yes(TPL.includes('mode="params"'), 'Params 页签仍复用 BodyKvRows')
  yes(SRC.includes('data-group') === false, '卡片不再自带键值行实现（统一走 BodyKvRows）')
}

console.log('\n== 5) 视觉修复的 CSS 值（12 条）==')
{
  // 为什么单列一组：复审计实测发现，把 flex-wrap 改回 nowrap、把警告色改回
  // #e6a23c、把 dupKeys 整段删掉，npm test + build + e2e 全绿 —— 这些修复
  // 此前是「恒绿」的。按仓库既有范式（page-style.test.mts 的 ruleOf/propOf）
  // 把承重的 CSS 值逐条钉住。
  const css = SRC.slice(SRC.indexOf('<style scoped>'))
  const runCss = RUNNER.slice(RUNNER.indexOf('<style scoped>'))
  const ruleOf = (text: string, sel: string): string | null => {
    const i = text.indexOf(sel + ' {')
    if (i < 0) return null
    const end = text.indexOf('}', i)
    return text.slice(i, end + 1)
  }
  /** 同名规则可能有多条（TryRunner 的 .action-bar 就有两条），必须全收上来判 */
  const rulesOf = (text: string, sel: string): string[] => {
    const out: string[] = []
    let i = text.indexOf(sel + ' {')
    while (i >= 0) {
      const end = text.indexOf('}', i)
      out.push(text.slice(i, end + 1))
      i = text.indexOf(sel + ' {', end)
    }
    return out
  }
  const cssNoComment = css.replace(/\/\*[\s\S]*?\*\//g, '')

  // 5.1 风险警告必须能独占一行（nowrap 会让它被 4 个 flex-shrink:0 的按钮挤成窄条）
  const bars = rulesOf(runCss, '.action-bar')
  yes(bars.length >= 2 && bars.some((r) => /flex-wrap:\s*wrap/.test(r)),
     '★某条 .action-bar 规则是 flex-wrap: wrap（改回 nowrap 会让安全警告在 1024–1440px 变竖排）')
  yes(!bars.some((r) => /nowrap/.test(r)), '★没有任何 .action-bar 规则含 nowrap（多规则下也拦得住）')

  // 5.2 EP 默认 warning 对比度只有 2.04:1，安全警告必须局部覆盖
  yes(/#8a5a00/.test(runCss), '★风险警告文字覆盖成 #8a5a00（EP 默认 #e6a23c 只有 2.04:1）')
  yes(/try-risk/.test(runCss) && /\.el-alert__title/.test(runCss), '覆盖挂在 .try-risk 的 el-alert__title 上')

  // 5.3 卡内弱化文字必须过 AA（#7a7a7a 只有 3.88:1）
  yes(!/#7a7a7a/.test(cssNoComment),
     '★卡片 CSS 里不再有 #7a7a7a（说明/提示/占位符已提到 #8a8a8a / #9ca3af）')
  const note = ruleOf(css, '.trc-pane-note')
  yes(!!note && /#8a8a8a/.test(note!), '页签说明文字用 #8a8a8a（4.83:1）')
  const ph = ruleOf(css, '.trc-native-input::placeholder')
  yes(!!ph && /#9ca3af/.test(ph!), '输入框占位符用 #9ca3af（6.57:1）')

  // 5.4 焦点环：深色底上只变 1px 边框色不够看
  yes(/outline:\s*2px solid #8a8a8a/.test(css), '★控件 focus-visible 有 2px #8a8a8a 轮廓')

  // 5.5 重复参数警告不能整个消失（复审计：删掉它全链照样绿）
  yes(!!ruleOf(css, '.trc-dup'), '.trc-dup 有 CSS 规则')
  yes(/v-if="dupKeys.length"/.test(TPL), 'Params 页签按 dupKeys.length 条件渲染警告')
  yes(/if \(!r\.enabled \|\| !r\.key\) continue/.test(SRC),
     '★dupKeys 只数会发出去的行（停用行不算重复，否则误报且文案说错）')

  // 5.6 Params 页签与 BodyKvRows 的接线（组 1 只查到函数存在，查不到接线）
  yes(/<body-kv-rows[^>]*@update:model-value="onQueryRows"/.test(TPL),
     '★body-kv-rows 的 @update:model-value 接到 onQueryRows')

  // ---- 6) 页签定高 + 内容铺满（第 52 轮，用户反馈「高度不统一 / 没铺满」）----
  // 定高容器 → 每个页签 = 填充区（吃掉剩余高度、内部滚）+ 说明行（固定）。
  const panesRule = rulesOf(cssNoComment, '.trc-panes')[0] || ''
  yes(/height:\s*260px/.test(panesRule), '★.trc-panes 定高 260px（切页签卡片不跳）')
  yes(/flex-direction:\s*column/.test(panesRule), '.trc-panes 是纵向 flex 容器')

  const paneRule = rulesOf(cssNoComment, '.trc-pane')[0] || ''
  yes(
    /flex:\s*1/.test(paneRule) && /min-height:\s*0/.test(paneRule),
    '★.trc-pane 吃满容器且可收缩（缺 min-height:0 会被内容撑破）',
  )

  const fillRule = rulesOf(cssNoComment, '.trc-pane-fill')[0] || ''
  yes(
    /flex:\s*1/.test(fillRule) && /overflow:\s*auto/.test(fillRule),
    '★.trc-pane-fill 吃满剩余高度并内部滚动（否则 Headers 文本框只有 4 行、下面一片黑）',
  )
  eq((TPL.match(/class="trc-pane"/g) || []).length, 3, '三个页签都挂了 .trc-pane')
  eq((TPL.match(/class="trc-pane-fill/g) || []).length, 3, '三个页签都有填充区')

  const taRule = rulesOf(cssNoComment, '.trc-fill-ta')[0] || ''
  yes(/height:\s*100%/.test(taRule), '★Headers 文本框铺满（height:100%）')
  yes(TPL.includes('op-code-input trc-fill-ta'), 'Headers 文本框用了 trc-fill-ta')

  // 选中态不许改字重：改字重会让按钮变宽，整组宽度跟着跳（实测 167→174px）
  const onRule = rulesOf(cssNoComment, '.trc-fmt-btn.is-on')[0] || ''
  yes(!onRule.includes('font-weight'), '★选中态不改字重（否则格式按钮组宽度跟着跳）')

  // 计数徽标：固定宽高 + 空白占位，否则出现/消失时页签宽度跳
  const badgeRule = rulesOf(cssNoComment, '.trc-tab-n')[0] || ''
  yes(
    /min-width/.test(badgeRule) && /height/.test(badgeRule),
    '★徽标固定宽高（否则计数出现/消失时页签宽度跳）',
  )
  yes(cssNoComment.includes('.trc-tab-n.is-blank'), '空白徽标用 is-blank 占位')
  yes(TPL.includes("'is-blank': !tab.count"), '徽标始终渲染（无计数时 is-blank）')

  // 页签选中下划线：用 border-bottom，不许回到 ::after + 硬编码偏移（会悬空/错位）
  const tabRule = rulesOf(cssNoComment, '.trc-tab')[0] || ''
  yes(/border-bottom:\s*2px\s*solid\s*transparent/.test(tabRule),
     '★页签留 2px 透明下边框（选中/未选中高度一致）')
  const tabOnRule = rulesOf(cssNoComment, '.trc-tab.is-on')[0] || ''
  yes(/border-bottom-color/.test(tabOnRule), '★选中态靠 border-bottom-color 画下划线（天然贴底）')
  yes(!cssNoComment.includes('.trc-tab.is-on::after'),
     '★不再用 ::after 硬编码 bottom 偏移（那是下划线悬空/错位的根因）')

  // 格式化入口只能有**一个**：第 52 轮曾在 raw 文本框旁再加一个，与工具栏刷子图标重复
  eq(
    (TPL.match(/t\('try\.formatJsonAria'\)/g) || []).length,
    1,
    '★格式化入口只有一个（工具栏刷子图标；不许在编辑区再放一个）',
  )
  yes(TRY_ZH.includes("formatJsonAria: '格式化 JSON'"), '★格式化入口的无障碍名仍是「格式化 JSON」')

  // Content-Type 同步不能删用户已有的 headers（否则 Headers 计数 1↔0 来回跳）
  yes(SRC.includes('if (!ct) return'), '★none/form-data 不动用户 headers')
}

console.log(`\n${fails === 0 ? '✅' : '❌'} ${pass} 条断言全部通过${fails ? `，${fails} 条失败` : ''}`)
if (fails) process.exit(1)
