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
 * ============================= 断言清单（5 组 / 75 条）============================
 *   1) 每个发送字段都有上报路径（12）★ 就是抓 method 漏 @change 的那条
 *   2) 四个插槽名与 CodeTemplateCard 对得上（5）
 *   3) 模板用到的 trc-* 类都有 CSS 规则，且没有死规则（3）
 *   4) 关键文案/钩子没被误删（12）
 *   5) 视觉修复的 CSS 值（43）★ 防「改回去了没人拦」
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

console.log('\n== 1) 每个发送字段都有上报路径（12 条）==')
{
  // 抓到的方法漏 @change：模板里 v-model 绑到 local.* 的控件，必须自带 @input /
  // @change，或者 value 交给具名处理器（onHeadersInput / onQueryRows / applyExpand）。
  // Task 10：路径 / Headers / raw body 换成 VarInput/VarTextArea，原生控件从 7 降到 4：
  // 方法 select、raw 子类型 select、客户端 IP input、放大编辑 textarea。
  // 变量输入框没有 v-model，必须由 @update:model-value 显式上报 —— 下面逐条钉住。
  const controls = [...TPL.matchAll(/<(select|input|textarea)\b[^>]*>/g)].map((m) => m[0])
  yes(controls.length === 4, `卡片里共有 4 个原生控件（实际 ${controls.length}）`)

  yes(
    /<select[^>]*v-model="bodyRawType"[^>]*@change="applyBodyToCtx"/.test(TPL),
    '★raw 子类型 select 有 @change 上报（否则切 json/xml 不生效）',
  )
  const bound = controls.filter((c) => /v-model="local\./.test(c))
  eq(bound.length, 2, '2 个原生控件 v-model 到 local.*（方法/客户端 IP）')

  const silent = bound.filter((c) => !/@(input|change)=/.test(c))
  eq(silent, [], '★没有任何 local.* 控件是光秃秃的 v-model（每个都必须能上报父组件）')

  yes(/<var-text-area[^>]*:model-value="headersText"[^>]*@update:model-value="onHeadersTextInput"/.test(TPL),
     'headers VarTextArea 走 onHeadersTextInput（漏了它 Headers 改动不上报）')
  yes(/<var-input[^>]*:model-value="local\.path(?: \|\| '')?"[^>]*@update:model-value="onPathInput"/.test(TPL),
     '★路径 VarInput 走 onPathInput（漏了它发出去的是旧路径）')
  yes(/<var-text-area[^>]*:model-value="local\.body[^"]*"[^>]*@update:model-value="onRawBodyInput"/.test(TPL),
     '★raw body VarTextArea 走 onRawBodyInput（漏了它发出去的 body 是旧的）')
  yes(/<textarea[^>]*v-model="expandText"/.test(TPL) && SRC.includes('function applyExpand'),
     '放大编辑 textarea 走 applyExpand')

  // 逐个钉住，别让上面那条被"控件数量变了"绕过
  yes(/<select[^>]*v-model="local\.method"[^>]*@change="commit"/.test(TPL),
     '★方法 select 挂 @change="commit"（漏了它：只改方法时发出去的是旧方法）')
  yes(/<input[^>]*v-model="local\.client_ip"[^>]*@input="commit"/.test(TPL), '客户端 IP input 挂 @input="commit"')

  const handlers = [...SRC.matchAll(/function (on\w+|applyExpand|commit)\(/g)].map((m) => m[1])
  yes(handlers.includes('onHeadersInput') && handlers.includes('onQueryRows'),
     'headers / query 各有具名处理器（onHeadersInput / onQueryRows）')
  yes(handlers.includes('onPathInput') && handlers.includes('onHeadersTextInput') && handlers.includes('onRawBodyInput'),
     '三个变量输入框各有具名上报处理器')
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
  const missing = [...used].filter((c) => !defined.has(c) && c !== 'trc-path-input' && !c.startsWith('trc-tab') && !c.startsWith('trc-fmt'))
  eq(missing, [], `模板用到的 ${used.size} 个 trc-* 类全都有 CSS 规则（除钩子/共享页签类）`)
  const dead = [...defined].filter((c) => !used.has(c) && !c.startsWith('trc-tab'))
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
  yes(/<HttpTabs[\s\S]*?id-prefix="trc"/.test(TPL), '试一试页签条接入共享 HttpTabs（trc）')
  yes(/<HttpTabs[\s\S]*?:aria-label="t\('try.tablistAria'\)"/.test(TPL), '试一试 tablist 有 aria-label')
  yes(/import\s+HttpTabs/.test(SRC), '试一试从 common 引入 HttpTabs')
  yes(TPL.includes('role="tabpanel"'), '面板有 tabpanel 语义')
  yes(TPL.includes('id="pathEcho"') || TPL.includes('class="trc-echo"'), 'path_params 只读回显还在')
  yes(TPL.includes("t('try.echoExtracted')") && TRY_ZH.includes("echoExtracted: '由路径提取 · 只读'"),
      '回显标注「只读」（不让人以为能改）')
  yes(TPL.includes('mode="params"'), 'Params 页签仍复用 BodyKvRows')
  yes(SRC.includes('data-group') === false, '卡片不再自带键值行实现（统一走 BodyKvRows）')
}

const SHARED_SRC = readFileSync(new URL('../src/components/common/HttpTabs.vue', import.meta.url), 'utf8')
const sharedCss = SHARED_SRC.slice(SHARED_SRC.indexOf('<style scoped>'))

console.log('\n== 5) 视觉修复的 CSS 值（43 条）==')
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

  // 5.2 安全警告的对比度由全局 el-alert 皮肤兜底（2026-11-07 收口）
  //     原先这里局部写死 #8a5a00 / #b45309；现在 warning 类型统一走
  //     --mp-color-warning（浅色 soft 底 5.69:1 / 深色 chip 档 6.50:1），
  //     局部副本必须退役，否则两份实现早晚漂移。
  //     ⚠️ 判「没有写死色值」必须剥注释：上面的说明本身就引用了这些色值。
  const runCssNoComment = runCss.replace(/\/\*[\s\S]*?\*\//g, '')
  const riskRules = [...runCssNoComment.matchAll(/\.try-risk[^{]*\{[^}]*\}/g)].map((m) => m[0])
  yes(riskRules.length > 0 && riskRules.some((r) => /margin-bottom:\s*8px/.test(r)),
     '.try-risk 规则仍在且保留布局属性（margin-bottom 8px）')
  yes(!/#8a5a00|#b45309|#e6a23c/.test(runCssNoComment),
     '★风险警告不再写死 #8a5a00 / #b45309 / #e6a23c（色值由全局 alert 语义 token 给）')
  /* 只钉小写 hex 挡不住 var(--el-color-warning) / rgb(230,162,60) /
     大写 #E6A23C；这里直接禁止 .try-risk 的任何 alert 覆盖声明 color。 */
  yes(riskRules.every((r) => !/\{[^}]*color\s*:/.test(r)),
     '★.try-risk 的 alert 覆盖不再写任何 color（含 var()/rgb()/大写 hex）')
  const dryTrunc = ruleOf(runCssNoComment, '.dry-truncated')
  yes(!!dryTrunc && /var\(--mp-color-warning\)/.test(dryTrunc!),
     'dry-run 截断提示用 --mp-color-warning（明暗两套都达标）')

  /* 2026-11-17（impeccable side-tab）：结论卡只用 1px 全边框。一侧 3px 彩条
     是典型的 AI 生成 UI 装饰；卡片已有图标 + 标题 + 胶囊三重语义信号，
     颜色不是唯一通道。这条挡住把它加回来。 */
  /* 主规则在 TryRunner 的样式里，且 `.try-risk, .dry-result { … }` 会先被
     `indexOf('.dry-result {')` 命中 —— 必须收全部块，用 border-radius 认出
     主块，再对**所有** .dry-result 块做否定断言。 */
  const dryResultBlocks = [...runCssNoComment.matchAll(/[^{}]*\.dry-result[^{]*\{[^}]*\}/g)]
    .map((m) => m[0])
  const dryResultRule = dryResultBlocks.find((b) => /border-radius:/.test(b)) || ''
  yes(
    !!dryResultRule &&
      /border:\s*1px solid var\(--mp-color-border-light\)/.test(dryResultRule) &&
      dryResultBlocks.every((b) => !/border-(?:left|right|top|bottom)\s*:/.test(b)),
    '★.dry-result 用 1px 全边框，不用单边彩条强调（side-tab 是 AI 味装饰）',
  )

  /* 2026-11-17 发送结果卡重做：与仅匹配结论卡同构（结论头 → 地址 → 分区块）。
     响应头/响应体必须走同一种折叠块；混用原生 <details> 与手写 summary 会
     长出两套折叠样式（旧版就是这个毛病）。 */
  const RUNNER_TPL = stripComments(RUNNER.slice(0, RUNNER.indexOf('<script setup')))
  const sendBlocks = [...runCssNoComment.matchAll(/[^{}]*\.send-result[^{]*\{[^}]*\}/g)]
    .map((m) => m[0])
  const sendRule = sendBlocks.find((b) => /border-radius:/.test(b)) || ''
  yes(
    !!sendRule &&
      /border:\s*1px solid var\(--mp-color-border-light\)/.test(sendRule) &&
      !/border-(?:left|right|top|bottom)\s*:/.test(sendRule),
    '★.send-result 用 1px 全边框、无单边彩条（与结论卡同一语言）',
  )
  yes(/border-radius:\s*var\(--mp-radius-md\)/.test(sendRule),
     '.send-result 与结论卡同一圆角档（不再是 4px 直角）')
  yes((RUNNER_TPL.match(/class="sr-block-head"/g) || []).length === 2,
     '★响应头/响应体都用 sr-block-head 折叠块（两块，禁混一套原生 details）')
  yes(!/<details/.test(RUNNER_TPL), '★发送结果不再出现原生 <details>')
  yes(
    RUNNER.includes('const headersOpen = ref(false)') &&
      RUNNER.includes('bodyOpen = ref(true)') &&
      RUNNER.includes('statusBand(sendResult.status)') &&
      RUNNER_TPL.includes('class="sr-chip"'),
    '默认态与皮肤：头收起/体展开、状态走分档 class、格式用中性 sr-chip',
  )
  yes(/\.sr-block-head:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--mp-color-primary\)/.test(runCssNoComment),
     '响应块标题行保留 2px 主题色 focus-visible 轮廓')
  yes(/\.sr-block-title\s*\{[^}]*font-size:\s*11px/.test(runCssNoComment)
      && /\.sr-block-title\s*\{[^}]*color:\s*var\(--mp-color-text-secondary\)/.test(runCssNoComment),
     '响应块标题沿用次级文字档（与卡片标题不同层级）')

  // 5.3 卡内弱化文字必须过 AA（#7a7a7a 只有 3.88:1）
  yes(!/#7a7a7a/.test(cssNoComment),
     '★卡片 CSS 里不再有 #7a7a7a（说明/提示/占位符已提到 #8a8a8a / #9ca3af）')
  const note = ruleOf(css, '.trc-pane-note')
  yes(!!note && /var\(--code-text-secondary\)/.test(note!),
     '页签说明文字走 --code-text-secondary（深色 #858585 在 #1e1e1e 上 4.52:1，浅色 #64748b 在 #fafbfc 上 4.59:1）')
  const ph = ruleOf(css, '.trc-native-input::placeholder')
  /* 项目 B（代码区主题化）后占位符走 --code-placeholder：卡片会随主题变浅底，
     写死 #9ca3af 在浅色下只有 ~2.4:1。深色值仍是 #9ca3af（6.57:1），
     浅色值取 theme.css 的 :root 档 —— 两边都要断言，否则「换成变量」可能
     把对比度要求悄悄丢掉。 */
  const THEME_CSS = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
  const darkBlock = THEME_CSS.slice(THEME_CSS.indexOf(':root[data-theme="dark"]'))
  const phDark = /--code-placeholder:\s*(#[0-9a-fA-F]{6})/.exec(darkBlock)?.[1]
  const phLight = /--code-placeholder:\s*(#[0-9a-fA-F]{6})/.exec(THEME_CSS)?.[1]
  yes(!!ph && /var\(--code-placeholder\)/.test(ph!),
     '输入框占位符走 --code-placeholder（随主题换色，不再写死）')
  yes((phDark || '').toLowerCase() === '#9ca3af',
     `★深色占位符仍是 #9ca3af（6.57:1；实测 ${phDark}）`)
  yes((phLight || '').toLowerCase() === '#64748b',
     `★浅色占位符 #64748b（#fafbfc 上 4.59:1；实测 ${phLight}）`)

  // 5.4 焦点环：深色底上只变 1px 边框色不够看
  yes(/outline:\s*2px solid var\(--code-text-secondary\)/.test(css),

     '★控件 focus-visible 有 2px 主题色轮廓（随明暗切换）')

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
  /* 第 74 轮（用户：试一试没有正确铺满）：定高 260px 改成跟随卡片剩余高度。
     容器高度仍由外层 flex 分配决定、不随页签内容变化，切页签不会跳；
     同时必须可收缩（min-height:0），否则内容会把卡片撑破。 */
  yes(
    /flex:\s*1\s+1\s+auto/.test(panesRule) &&
      /min-height:\s*0/.test(panesRule) &&
      !/height:\s*\d+px/.test(panesRule),
    '★.trc-panes 吃满卡片剩余高度且可收缩（不再定高 260px）',
  )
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
  /* 2026-11-17：只给根写 height:100% 是「看起来铺满了」的假修复 —— 中间层
     .el-textarea 是 EP 的 display:inline-block / height:auto，会把高度截断。
     实测填充区 461.8px、文本框只有 70px（rows=3），下方一片深色空白。
     高度链必须逐层传：容器 flex 列 → .el-textarea flex:1 → inner flex:1，
     缺任何一层都退回三行高，所以三层各钉一条（旧断言只钉了根，正是漏网处）。 */
  yes(/display:\s*flex/.test(taRule) && /flex-direction:\s*column/.test(taRule),
     '★.trc-fill-ta 自身是纵向 flex（只写 height:100% 撑不住内部 textarea）')
  const taWrapRule = rulesOf(cssNoComment, '.trc-fill-ta :deep(.el-textarea)')[0] || ''
  yes(
    !!taWrapRule &&
      /flex:\s*1/.test(taWrapRule) &&
      /display:\s*flex/.test(taWrapRule) &&
      /flex-direction:\s*column/.test(taWrapRule) &&
      /min-height:\s*0/.test(taWrapRule),
    '★中间层 .el-textarea 显式 flex:1 / display:flex / min-height:0（EP 默认 inline-block 会断链）',
  )
  const taInnerRule = rulesOf(cssNoComment, '.trc-fill-ta :deep(.el-textarea__inner)')[0] || ''
  yes(
    !!taInnerRule && /flex:\s*1/.test(taInnerRule) && /height:\s*100%/.test(taInnerRule),
    '★内层 .el-textarea__inner 吃满剩余高度（flex:1 + height:100%）',
  )
  // 2026-11-14（P1-1）：.op-code-input 带 overflow-x:auto，挂在 VarTextArea 根
  // wrapper 上会裁掉候选浮层；皮肤已下沉到 .trc-fill-ta 的 deep 规则。
  yes(TPL.includes('class="trc-fill-ta"'), 'Headers 文本框用了 trc-fill-ta（不再挂 op-code-input）')

  // 选中态不许改字重：改字重会让按钮变宽，整组宽度跟着跳（实测 167→174px）
  const onRule = rulesOf(cssNoComment, '.trc-fmt-btn.is-on')[0] || ''
  yes(!onRule.includes('font-weight'), '★选中态不改字重（否则格式按钮组宽度跟着跳）')

  // 计数徽标：固定宽高 + 空白占位，否则出现/消失时页签宽度跳
  const badgeRule = rulesOf(sharedCss, '.htt-tab-n')[0] || ''
  yes(
    /min-width/.test(badgeRule) && /height/.test(badgeRule),
    '★徽标固定宽高（否则计数出现/消失时页签宽度跳）',
  )
  // 无计数时徽标零宽不占位（否则文字在按钮底块里偏左），max-width 过渡展开（勾选/取消不跳闪）。
  const blankRule = rulesOf(sharedCss, '.htt-tab-n.is-blank')[0] || ''
  yes(/max-width:\s*0/.test(blankRule) && !/visibility:\s*hidden/.test(blankRule),
      '空白徽标零宽且不占位（否则无计数时文字不居中）')
  yes(/transition:[^;]*max-width/.test(badgeRule), '空白徽标宽度带过渡（勾选/取消不跳闪）')
  const SHARED_TPL = readFileSync(new URL('../src/components/common/HttpTabs.vue', import.meta.url), 'utf8')
  yes(/\bis-blank\b/.test(SHARED_TPL) && !/v-if="tab\.count"/.test(SHARED_TPL),
      '徽标始终渲染（共享组件内按 is-blank 隐藏）')

  // 页签选中下划线：共享组件读同一份判据，调用方不再自带第二套 CSS
  const tabRule = rulesOf(sharedCss, '.htt-tab')[0] || ''
  yes(/border-bottom:\s*2px\s*solid\s*transparent/.test(tabRule),
     '★共享页签留 2px 透明下边框（选中/未选中高度一致）')
  const tabOnRule = rulesOf(sharedCss, '.htt-tab.is-on')[0] || ''
  yes(/border-bottom-color/.test(tabOnRule), '★选中态靠 border-bottom-color 画下划线（天然贴底）')
  yes(!sharedCss.includes('.htt-tab.is-on::after'),
     '★不再用 ::after 硬编码 bottom 偏移（那是下划线悬空/错位的根因）')
  yes(!cssNoComment.includes('.trc-tab.is-on'), '试一试不再自带第二套 trc-tab 选中样式')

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
