/**
 * 全局助手 dock 守卫（Task 11）。
 *
 * 钉三件事：
 *   1. 面板确实挂在 App.vue，且只在「已登录 + 非登录页」出现 —— 挂错层会让
 *      登录页也冒出一个悬浮球，或者页面切走后助手消失。
 *   2. 中英文案键集合逐字相同（缺键在运行期只会渲染出原始 key，不会报错）。
 *   3. 两个新组件没有中文硬编码 —— 判据复用 CJK 守卫的基线机制：基线里
 *      **没有**这两个文件，就意味着它们的中文字符串数必须为 0（加基线等于
 *      给自己开后门，本守卫直接把它判红）。
 */
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import enAssistant from '../src/locales/en/aiAssistant.ts'
import zhAssistant from '../src/locales/zh-CN/aiAssistant.ts'
import { mayBeCapabilityOverview } from '../src/utils/assistantIntents.ts'
import {
  OVERLAY_LABEL_KEYS,
  PAGE_LABEL_KEYS,
  pageLabelKey,
} from '../src/utils/assistantPageContext.ts'
import {
  bodyOf,
  matchBrace,
  stripComments as stripGuardComments,
} from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
/** 去掉块注释/HTML 注释，避免把注释里的示例当成真实实现（假绿）。 */
const stripComments = (src: string) =>
  src
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|--)/.test(line))
    .join('\n')
/** 只看代码行：注释里出现 `provide(...)` / 组件名是说明文字，不是实现。 */
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
    .join('\n')

const appCode = codeOnly(stripComments(read('src/App.vue')))
const dockRaw = read('src/components/assistant/AiAssistantDock.vue')
const dock = stripComments(dockRaw)
// 分支判定使用共享 stripComments：注释（含行尾 //）必须先消失，
// 否则把真实调用注释掉仍会被文本断言当成实现。
const dockNoComments = stripGuardComments(dockRaw)
const bubble = stripComments(read('src/components/assistant/AssistantMessage.vue'))
const dockCode = codeOnly(dock)
const assistantStoreCode = codeOnly(stripComments(read('src/stores/assistant.ts')))
const bubbleCode = codeOnly(bubble)
/** 按大括号配对取 `@media (...) { ... }` 的正文：防「媒体查询存在、规则却在外面」的假绿。 */
function mediaBlock(src: string, header: RegExp): string {
  const m = header.exec(src)
  if (!m) return ''
  const open = src.indexOf('{', m.index)
  let depth = 0
  for (let i = open; i < src.length; i++) {
    if (src[i] === '{') depth++
    else if (src[i] === '}' && --depth === 0) return src.slice(open + 1, i)
  }
  return ''
}
const hoverMedia = mediaBlock(dock, /@media\s*\(hover:\s*hover\)/)
const reducedMedia = mediaBlock(dock, /@media\s*\(prefers-reduced-motion:\s*reduce\)/)
const forcedColorsMedia = mediaBlock(dock, /@media\s*\(forced-colors:\s*active\)/)
const shortViewportMedia = mediaBlock(dock, /@media\(max-height:420px\)/)
/** 取去注释后的 `if (cond) { ... } else { ... }` 的 then/else 正文。 */
function ifElseBodies(src: string, cond: string): { then: string; else: string | null } | null {
  const escaped = cond.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const m = new RegExp(`\\bif\\s*\\(\\s*${escaped}\\s*\\)\\s*\\{`).exec(src)
  if (!m) return null
  const open = src.indexOf('{', m.index)
  const close = matchBrace(src, open)
  if (open < 0 || close < 0) return null
  const then = src.slice(open + 1, close)
  const rest = src.slice(close + 1)
  const em = /^\s*else\s*\{/.exec(rest)
  if (!em) return { then, else: null }
  const elseOpen = close + 1 + em[0].lastIndexOf('{')
  const elseClose = matchBrace(src, elseOpen)
  return elseClose < 0 ? null : { then, else: src.slice(elseOpen + 1, elseClose) }
}
const grantBody = bodyOf(dockNoComments, 'async function onActionGrant(')
const replayBranches = ifElseBodies(grantBody, 'replay')

console.log('\n== 挂载位置与显示条件 ==')
yes(/AiAssistantDock\.vue'/.test(appCode), 'App.vue 引入 AiAssistantDock')
yes(/<AiAssistantDock\b/.test(appCode), 'App.vue 挂载 <AiAssistantDock>')
yes(/route\.name\s*!==\s*['"]login['"]/.test(appCode), '登录页不显示（按路由名判断）')
yes(/authStore\.token|useAuthStore\(\)/.test(appCode), '按 auth store 的 token 判断登录')

console.log('\n== 组件契约 ==')
yes(/useAssistantStore\(\)/.test(dockCode), 'dock 使用 assistant store')
yes(/inject\b[\s\S]{0,120}['"]openManual['"]/.test(dockCode), 'dock 通过 openManual 打开手册（Task 12 的注入键）')
yes(/t\(\s*['"]aiAssistant\.button['"]\s*\)/.test(dockCode), '悬浮球 aria-label 走 i18n 的 aiAssistant.button')
const navigateCode = /router\.push\(\{\s*name/.test(dockCode) || /router\.push\(\{\s*name/.test(bubbleCode)
yes(navigateCode, '跳转按钮走 router.push({ name })')
yes(/defineProps<\{\s*message:/.test(bubbleCode), 'AssistantMessage 通过 props 接收消息')
yes(/citations/.test(bubbleCode), 'AssistantMessage 渲染 citations')
yes(/navigate/.test(bubbleCode), 'AssistantMessage 渲染 navigate')
// 长手册标题曾把 chip 内部折成两行，底部引用块看起来像一块乱码
// （2026-11-16 用户实拍）。单行省略只作用于 .ai-cites：计划徽标也复用
// .ai-chip，但它是没有 title 的 span，截断后长 client_id 无法查看全文
// （审计 P2-3）。选择器必须行锚定，否则旧正则会被 `.ai-cites .ai-chip`
// 满足而假绿（审计 P2-4）。
const citeChipCss = bubbleCode.match(/^\s*\.ai-cites \.ai-chip\s*\{([^}]*)\}/m)?.[1] ?? ''
const baseChipCss = bubbleCode.match(/^\s*\.ai-chip\s*\{([^}]*)\}/m)?.[1] ?? ''
yes(/min-width:\s*0/.test(citeChipCss), '引用 chip 允许 flex 收缩（min-width: 0）')
yes(/overflow:\s*hidden/.test(citeChipCss), '引用 chip 裁切溢出（ellipsis 生效前提）')
yes(/white-space:\s*nowrap/.test(citeChipCss), '引用 chip 不在内部折行')
yes(/text-overflow:\s*ellipsis/.test(citeChipCss), '超长引用 chip 以省略号收尾')
yes(!/white-space:\s*nowrap/.test(baseChipCss), '单行截断不得作用于无 title 的计划徽标')
const citeButton = bubbleCode.slice(
  bubbleCode.indexOf('class="ai-chip"'),
  bubbleCode.indexOf('</button>', bubbleCode.indexOf('class="ai-chip"')),
)
const expectedChipTitle =
  ':title="`${c.title} · ${t(\'aiAssistant.openManual\')}`"'
yes(citeButton.includes(expectedChipTitle),
  '引用 chip 的 title 同时暴露完整标题与打开手册动作')

console.log('\n== 模型下拉的陈旧响应丢弃（2026-11-03 竞态）==')
// 删除/停用个人配置会触发 watcher 重拉下拉；先发的慢响应后到时会带回
// **删除前**的快照，把已删配置放回列表，头部标签（由 modelOptions 计算）
// 随之显示不存在的模型。Playwright 实测（stub 第 1 次延迟 8s、期间删除
// BBB）在无保护时复现：下拉重新出现 BBB-Other、头部停在它的模型名。
// 判据：loadModelOptions 里必须有「序号比较后才赋值」的形态 —— 只断言
// 存在 modelOptionsSeq 不够，赋值必须在守卫之后。
yes(
  /const seq = \+\+modelOptionsSeq[\s\S]{0,200}if \(seq !== modelOptionsSeq\) return[\s\S]{0,80}modelOptions\.value = rows/.test(dockCode),
  'loadModelOptions 用请求序号丢弃陈旧响应（晚到响应不得覆盖新列表）',
)

console.log('\n== 停用非生效配置后模型下拉也要重拉（2026-11-17）==')
// 只监听生效配置身份不够：停用一条「不是当前默认」的系统配置时
// store.config 不变，但 /available-ai-configs 已少了一条。
yes(/store\.configRevision/.test(dockCode),
  'watch 依赖 configRevision（否则非生效配置停用后下拉保留已停用项）')
yes(/configRevision\.value \+= 1/.test(assistantStoreCode),
  'refreshConfig 成功后递增 configRevision')
yes(/configRevision,/.test(assistantStoreCode), 'store 导出 configRevision')

console.log('\n== 确认卡事件转发（2026-11-01 实测回归）==')
// 取消按钮此前只转发 card、没有把消息对象传下去，onActionCancel 收到 undefined
// 后什么也不做 —— 卡片留在会话里，用户以为取消了其实还能点「确认执行」。
yes(
  /@action-cancel="\(card\) => onActionCancel\(card, m\)"/.test(dockCode),
  '取消事件必须带上消息对象（否则卡片摘不掉）',
)
// C6 spec §9.4 第 5 步：确认执行后跳转到新项目。此前只摘卡不改路由。
// 目标必须是子路由 `workbench-home`：`project-workbench` 是壳路由，按 name
// 推它不匹配任何子路由（主区空白 + 页面上下文静默为空，审计 P1-2）。
yes(
  /applyProjectCard\(card\)[\s\S]{0,400}card\.project_id[\s\S]{0,300}router\.push\(\{\s*name:\s*['"]workbench-home['"]/.test(dockCode),
  'C6 执行成功后跳转到 workbench-home',
)
// 按钮文案是「同意并继续」：授权成功后要自动重发触发消息，否则用户得把
// 同一句话再打一遍，grant 卡看起来像没生效（spec §9.4「同意 → 收集/生成」）。
yes(
  /onActionGrant[\s\S]{0,900}store\.send\(/.test(dockCode),
  '授权成功后自动续跑触发授权卡的用户消息',
)
// Task 13 实测回归：grant 重放只发正文，C4 生成卡在授权后丢失 page_state /
// generation_hint，退化成通用问答。重放必须取首次发送时留在内存的请求级上下文。
// P1-2（in-turn 快照）：WeakMap 里除请求级 opts 外还必须留 turnContext；
// 只存 requestOpts 时，授权后重放会退回当前 store.context（跨项目）。
const replaySetBlock = dockCode.match(
  /replayOpts\.set\(sent,\s*\{([\s\S]{0,240}?)\}\)/,
)?.[1] ?? ''
yes(
  /opts:\s*requestOpts/.test(replaySetBlock) && /\bturnContext\b/.test(replaySetBlock),
  '发送成功后把本轮请求级 opts 与 turnContext 快照挂到用户消息上（内存 WeakMap）',
)
// then：沿用首次发送的 opts 与快照；else（H7）：没有 WeakMap 快照时，只用
// 卡片自带 project_id 构造最小上下文重放，**不得**读当前上下文；卡片也没有
// 项目时才提示重新发送。M11 另钉 WeakMap 的键是 prev。
yes(
  !!replayBranches
    && /^\s*await store\.send\([\s\S]*?prev\.content,[\s\S]*?replay\.selectedConfigId,[\s\S]*?\{[\s\S]*?\.\.\.replay\.opts,[\s\S]*?turnContext:\s*replay\.turnContext,?[\s\S]*?\}\s*\)\s*$/.test(replayBranches.then)
    && !!replayBranches.else
    && /buildReplayFallbackContext\(\s*card\s*\)/.test(replayBranches.else)
    && !/store\s*\.\s*context/.test(replayBranches.else)
    && !/currentContext\s*\(/.test(replayBranches.else)
    && /if\s*\(\s*fallback\s*\)/.test(replayBranches.else)
    && /turnContext:\s*fallback/.test(replayBranches.else)
    && /replayContextExpired/.test(replayBranches.else),
  'grant 重放沿用同一轮 opts + turnContext；缺快照用卡片项目兜底，无项目提示重发',
)
// M11（final review P2-5）：上面只钉了分支形态；把 `replayOpts.get(prev)`
// 改成 `replayOpts.get(msg)`（grant 卡所在消息）时，if/else 与 send 形态全绿，
// 但重放会取错上下文。这里单独钉绑定键必须是循环里找到的最后一条用户消息 prev。
const replayBinding = grantBody.match(
  /const\s+replay\s*=\s*replayOpts\.get\(\s*([A-Za-z_$][\w$]*)\s*\)/,
)
yes(!!replayBinding, 'grant 重放显式读取 replayOpts（不得绕过 WeakMap）')
yes(replayBinding?.[1] === 'prev',
  `grant 重放的 replayOpts 键必须是 prev（实际 ${replayBinding?.[1] ?? '未找到'}）`)

console.log('\n== 超长输入与草稿归还 ==')
// 后端已改成截断继续（不再 422），但用户粘一段长文时仍有 maxlength 兜底。
// 2026-11-06 起用户要求不显示字数统计（计数条会压住最后一行文字）。
yes(/:maxlength="MESSAGE_LIMIT"/.test(dockCode), '输入框带上限（maxlength 截断）')
yes(!/show-word-limit/.test(dockCode), '输入框不显示字数统计')
// 发送失败（网络断、后端拒）时正文必须还回输入框：用户刚粘进来的一大段，
// 不该因为一次失败就没了。
yes(/const ok = await store\.send\(text(?:,\s*[^)]+)?\)/.test(dockCode), 'submit 等发送结果再收尾')
yes(
  /if \(!ok && !draft\.value\) draft\.value = text/.test(dockCode),
  '发送失败把草稿还回输入框（且不覆盖用户在等待期间新打的字）',
)
// 前后端各有一个上限，漂移了就会「前端允许发、后端偷偷截」——用户发完
// 才发现模型没看到后半段。直接读后端源码对账，不让两个数字各写各的。
const feLimit = dockCode.match(/const MESSAGE_LIMIT = (\d+)/)?.[1]
const beLimit = read('../backend/app/services/ai_assistant/prompt.py')
  .match(/^MESSAGE_LIMIT = (\d+)/m)?.[1]
yes(
  !!feLimit && feLimit === beLimit,
  `前端上限与后端 prompt.MESSAGE_LIMIT 一致（前端 ${feLimit} / 后端 ${beLimit}）`,
)

console.log('\n== 「去设置」直达个人中心 AI 配置 ==')
// /settings 是 requiresAdmin 路由：非管理员会被弹回项目列表。横幅的目标
// 人群恰恰是没有个人配置的普通用户，所以入口指向所有登录用户都能进的
// 个人中心；弹窗已下线（2026-11-25），跳转后刻意不关闭助手面板。
const goSettingsBody = dockCode.match(/function goSettings\(\) \{([\s\S]*?)\n\}/)?.[1] ?? ''
yes(goSettingsBody.length > 0, 'goSettings 函数体可定位（防空切片让否定断言假绿）')
yes(/router\.push\(\{\s*name:\s*'preferences',\s*query:\s*\{\s*tab:\s*'ai'\s*\}\s*\}\)/.test(goSettingsBody),
  '去设置跳 /preferences?tab=ai')
yes(!/closeAssistant/.test(goSettingsBody), '★去设置不关闭助手（2026-11-25 用户要求）')
yes(!/openPersonalAiSettings/.test(dockCode), 'dock 不再注入 openPersonalAiSettings')
yes(/router\.push\(\{\s*name:\s*['"]settings['"]/.test(dockCode) === false,
  '不跳到管理员路由 settings')
yes(!/provide\(['"]openPersonalAiSettings['"]/.test(appCode), 'App.vue 不再提供弹窗注入')
yes(!/<PersonalAiSettings\b/.test(appCode), 'App.vue 不再挂载个人配置对话框')

console.log('\n== 上下文随页面更新（spec D3）==')
// 面板是全局的、切页面不丢会话（D2），所以「打开时取一次上下文」不够：
// 在项目 A 打开面板，再导航到项目 B 的接口页，问「这个接口的入参」时必须
// 带 B 的 project_id / api_id，否则查询打向 A。
yes(/watch\(\s*\(\)\s*=>\s*route\.fullPath/.test(dockCode), 'watch 路由变化')
yes(/updateContext\(currentContext\(\)\)/.test(dockCode), '路由变化时更新 store 上下文')

console.log('\n== 上下文托盘：默认空 + 实体条目（Task 5）==')
// 2026-11-05 起上下文是「素材托盘」：默认空、用户显式添加（api/page/overlay
// 条目带 client_id），切页不自动增删、切项目才清空。顶层 page/overlay 键
// 已从发送契约删除（后端白名单见 items 条目解析），旧断言随之退役。
// 细粒度契约由 scripts/ai-assistant-context.test.mts 覆盖，这里留交叉锚点。
yes(
  /const contextItems = ref<AssistantContextItem\[\]>\(\[\]\)/.test(dockCode),
  '托盘条目默认空（素材模型，非自动附加）',
)
yes(
  /function removeItem\(clientId: string\)/.test(dockCode) && /class="ai-context-remove"/.test(dockCode),
  '托盘 chip 按 client_id 可删除',
)
yes(
  /v-for="ctx in contextItems"/.test(dockCode) && /:key="ctx\.client_id"/.test(dockCode),
  '托盘渲染条目 chips（key 用 client_id）',
)
yes(
  /function onContextCommand[\s\S]{0,500}addItem\(/.test(dockCode),
  '菜单命令走 addItem（显式添加，幂等去重）',
)
yes(
  /function removeItem[\s\S]{0,200}syncContext\(\)/.test(dockCode),
  '移除条目后同步 store',
)
yes(
  /function onContextCommand[\s\S]{0,700}syncContext\(\)/.test(dockCode),
  '添加条目后同步 store',
)
// 浮层开关不再自动改写托盘（旧 selectedOverlayKey watcher 已删）；
// activeOverlayKey 仅作为「添加当前浮层」菜单项的来源保留。
yes(
  /const activeOverlayKey = computed\(\(\) => overlayStore\.current\?\.key \?\? null\)/.test(dockCode),
  '浮层上下文取 overlay 栈顶（嵌套弹窗后开者优先）',
)
yes(/async function submit\(\)[\s\S]{0,200}syncContext\(\)/.test(dockCode), '发送前再同步一次')
// `project-workbench` 是壳路由：按 name 推它不会匹配任何子路由（主区空白，
// 且 route.name 不在页面键集合里 → 上下文静默为空，审计 P1-2）。
yes(!/name: 'project-workbench'/.test(dockCode), '助手跳转不使用壳路由 project-workbench')
yes(
  /router\.push\(\{ name: 'workbench-home', params: \{ id: card\.project_id \} \}\)/.test(dockCode),
  '建项目后跳工作台首页子路由（主区有内容、上下文可取）',
)
// 前端映射与后端白名单必须同集合：漂移会让「页面显示了、planner 却收不到」，
// 或反过来把未展示的浮层偷偷交给模型。直接读后端源码对账。
const backendPlanner = read('../backend/app/services/ai_assistant/v2/planner.py')
const backendPages = backendPlanner
  .match(/_PAGE_KEYS = frozenset\(\{([\s\S]*?)\n\}\)/)?.[1] ?? ''
const backendPageKeys = [...backendPages.matchAll(/"([^"]+)"/g)].map((m) => m[1]).sort()
const frontendPageKeys = Object.keys(PAGE_LABEL_KEYS).sort()
yes(
  backendPageKeys.length > 0
    && JSON.stringify(backendPageKeys) === JSON.stringify(frontendPageKeys),
  `前后端页面键集合一致（前端 ${frontendPageKeys.length} / 后端 ${backendPageKeys.length}）`,
)
const backendOverlays = backendPlanner
  .match(/_OVERLAY_KEYS = frozenset\(\{([\s\S]*?)\n\}\)/)?.[1] ?? ''
const backendOverlayKeys = [...backendOverlays.matchAll(/"([^"]+)"/g)].map((m) => m[1]).sort()
const frontendOverlayKeys = Object.keys(OVERLAY_LABEL_KEYS).sort()
yes(
  backendOverlayKeys.length > 0
    && JSON.stringify(backendOverlayKeys) === JSON.stringify(frontendOverlayKeys),
  `前后端浮层键集合一致（前端 ${frontendOverlayKeys.length} / 后端 ${backendOverlayKeys.length}）`,
)
// 双向对账：标签表里的每个浮层必须真的有人注册（否则永远选不到），
// 且组件里注册的 key 必须都在标签表里（否则渲染原始 key）。
const registeredOverlayKeys = new Set<string>()
for (const rel of readdirSync(`${root}src`, { recursive: true }) as string[]) {
  if (!rel.endsWith('.vue')) continue
  for (const m of read(`src/${rel}`).matchAll(/useAssistantOverlay\([^;]*?'([a-z][a-z-]*)'\)/g)) {
    registeredOverlayKeys.add(m[1])
  }
}
const labelSet = new Set(frontendOverlayKeys)
const orphans = [...registeredOverlayKeys].filter((k) => !labelSet.has(k)).sort()
const unregistered = frontendOverlayKeys.filter((k) => !registeredOverlayKeys.has(k))
yes(orphans.length === 0, `无孤儿注册键（${orphans.join(',') || 'none'}）`)
yes(unregistered.length === 0, `标签表全部已接线（未接 ${unregistered.join(',') || 'none'}）`)
yes(pageLabelKey('workbench-logs') === 'shell.nav.logs', '调用日志页复用侧栏同名文案')
yes(
  pageLabelKey('login') === null && pageLabelKey(undefined) === null,
  '登录页 / 空路由不展示页面标签',
)

console.log('\n== 停靠时弹层让位（2026-11-04）==')
// 弹层 append 到 body，`.app-view` 的 padding 管不到；不让位时右上角关闭键
// 会被 420px 面板盖住（用户实测：实时预览放大整块压进面板下面）。
yes(
  /body\.ai-dock-open \.el-overlay-dialog \{[^}]*padding-right:\s*var\(--ai-dock-width\)/.test(appCode),
  'El 对话框随面板让位',
)
yes(
  /body\.ai-dock-open \.el-overlay-message-box \{[^}]*padding-right:\s*var\(--ai-dock-width\)/.test(appCode),
  'El 确认框随面板让位',
)
yes(
  /body\.ai-dock-open \.el-overlay \.el-drawer \{[^}]*right:\s*var\(--ai-dock-width\)/.test(appCode),
  'El 抽屉随面板让位',
)
yes(
  /body\.ai-dock-open \.el-notification \{[^}]*right:\s*calc\(var\(--ai-dock-width\) \+ 16px\)/.test(appCode),
  '右上角通知不被面板盖住',
)
const exampleCode = read('src/components/workbench/ExampleEditor.vue')
yes(
  /:global\(body\.ai-dock-open \.preview-modal-mask\)/.test(exampleCode),
  '实时预览放大遮罩随面板让位（整条选择器包进 :global）',
)
// 全部放大框同口径：88%（按可用宽度）+ 84vh + border-box。用 88vw 会在
// 助手停靠后与 el-dialog 类放大框差出 ~90px（用户实测「大小不统一」）。
const previewModalCss = [...exampleCode.matchAll(/\.preview-modal \{([\s\S]*?)\n\}/g)].at(-1)?.[1] ?? ''
yes(/width:\s*88%/.test(previewModalCss), '实时预览放大宽度用 88%（与 el-dialog 同口径）')
yes(!/width:\s*88vw/.test(previewModalCss), '实时预览放大不再用 88vw')
yes(/box-sizing:\s*border-box/.test(previewModalCss), '实时预览放大含边框计算（与 el-dialog 尺寸逐像素一致）')
// scoped 编译器会把 `:global(body.x) .y` 截断成 `body.x { ... }` —— 子选择器
// 整段丢失且不报错，必须钉住写法。
yes(
  !/:global\(body\.ai-dock-open\)\s+\./.test(exampleCode),
  '不出现会被 scoped 截断的 :global(祖先) 后代 写法',
)

// 面板是固定高度的纵向 flex 容器。内容很长或配置警告出现时，消息区必须
// 自己滚动，头部/警告/输入区不能被 flex-shrink 挤到容器外（下半区消失）。
// 主规则可能写成 `.ai-body,.ai-task-body {...}`（逗号组），media query 里还有
// 覆写规则——逐条规则匹配而不是「第一个 .ai-body 开头的选择器」，否则 media
// 块的 padding 覆写会被误当成主规则（形状巧合，见守卫解析教训）。
const bodyCss = [...dock.matchAll(/\.ai-body(?:[,.][^{]*)?\s*\{([^}]*)\}/gs)]
  .map((m) => m[1]).find((css) => /overflow-y:\s*auto/.test(css)) ?? ''
yes(
  /flex:\s*1\s+1\s+auto;/.test(bodyCss)
    && /min-height:\s*0;/.test(bodyCss)
    && /overflow-y:\s*auto;/.test(bodyCss),
  '消息区占用剩余高度并允许内部滚动',
)
for (const section of ['ai-head', 'ai-warn', 'ai-foot']) {
  const css = dock.match(new RegExp('\\.' + section + '\\s*\\{([^}]*)\\}', 's'))?.[1] ?? ''
  yes(/flex:\s*0\s+0\s+auto;/.test(css), `${section} 不允许被 flex 压缩`)
}

console.log('\n== 会话级模型选择（0074）==')
// 每个会话有自己的 selected_config_id。切换会话不同步的话，按钮显示上一个
// 会话的模型，下次发送还会把旧选择写进新会话。
const selectConvBody =
  /function onSelectConversation\([^)]*\)\s*\{([\s\S]*?)\n\}/.exec(dockCode)?.[1] ?? ''
yes(/selected_config_id/.test(selectConvBody), '切换会话时读取该会话的模型选择')
yes(/selectedModelId\.value\s*=/.test(selectConvBody), '切换会话时更新模型选择状态')

console.log('\n== 无配置时确定性导航仍可用 ==')
// 页面导航不调用模型。无个人配置的普通用户说「打开审计」也必须能执行，
// 否则全局入口在最基础的 C2 能力上就是失效的。
yes(/canSend = computed\(\(\) => \{[\s\S]{0,200}isNavigationIntent/.test(dockCode),
  'canSend 放行确定性导航意图')
// 前端别名/动词与后端 capabilities.py 必须同源：两套各写各的必然漂移，
// 漂移的形态就是「前端放行了、后端路由不到」或反之。
const intentsCode = read('src/utils/assistantIntents.ts')
const beCap = read('../backend/app/services/ai_assistant/capabilities.py')
const sharedWords = ['项目列表', '审计', '用户管理', '设置', '打开', '跳到', '跳转', '看看', '进入']
const drifted = sharedWords.filter((w) => !intentsCode.includes(w) || !beCap.includes(w))
yes(drifted.length === 0, drifted.length === 0
  ? `导航别名/动词前后端逐字一致（${sharedWords.length} 词）`
  : `前后端导航词不一致：${drifted.join(', ')}`)

console.log('\n== 无配置时能力总览仍可用 ==')
// 能力总览和导航一样不调模型。无配置时若发送门继续拦，「不要求模型配置」
// 只在 API 层成立，默认 UI 不可达（审计 P1-1）。前端判据只用于放行，
// 真正路由/是否回答仍由后端决定。
yes(mayBeCapabilityOverview('你能做什么'), '放行「你能做什么」')
yes(mayBeCapabilityOverview('你有哪些功能'), '放行「你有哪些功能」')
yes(mayBeCapabilityOverview('你能帮我做什么'), '放行「你能帮我做什么」')
yes(mayBeCapabilityOverview('What can you do?'), '放行英文能力问法')
yes(!mayBeCapabilityOverview('帮我创建一个项目'), '不误放行创建项目')
yes(/canSend = computed\(\(\) => \{[\s\S]{0,240}mayBeCapabilityOverview/.test(dockCode),
  'canSend 放行能力总览')

console.log('\n== 失效 pin 就地重选（不逼新开会话）==')
// 会话 pin 的配置被删/停用后，用户要能当场换一个可用模型；逼用户新开会话
// 会丢掉当前上下文。失效分支的按钮必须展开模型下拉。
yes(/selected_config_invalid[\s\S]{0,260}openModelDropdown\s*\(/.test(dockCode),
  '失效提示的按钮展开模型下拉')
yes(/modelDropdownRef\.value\?\.handleOpen\(\)/.test(dockCode),
  '重新选择调用 el-dropdown 的 handleOpen')
yes(/v-else-if="selectedModelId != null"[\s\S]{0,160}startNewChat/.test(dockCode),
  '非失效的手动选择才保留新开会话入口')

console.log('\n== 中文输入法回车不得误发 ==')
// 输入拼音时按回车是**选候选词**，不是发送。el-input 的 keydown 此时带着
// isComposing=true（部分浏览器是 keyCode 229）。不挡的话，半成品拼音会被
// 当成消息发出，草稿同时清空——中文用户每条消息都可能踩到。
yes(/@keydown\.enter\.exact\.prevent="onEnter"/.test(dockCode), '回车走 onEnter 包装')
yes(/e\.isComposing/.test(dockCode), 'onEnter 检查 isComposing')
yes(/keyCode\s*===\s*229/.test(dockCode), 'onEnter 兼容 keyCode 229')

console.log('\n== 双语文案 ==')
const zhKeys = Object.keys(zhAssistant).sort()
const enKeys = Object.keys(enAssistant).sort()
yes(zhKeys.join(',') === enKeys.join(','), `中英键集合相同（zh=${zhKeys.length} / en=${enKeys.length}）`)

// 文案对象允许一层嵌套（如 v2Status 是状态 → 文案的映射）。空值与
// 中文残留必须检查到叶子，否则嵌套里的漏译会整片静默漏过。
function stringLeaves(obj: Record<string, unknown>, prefix = ''): Array<[string, string]> {
  const leaves: Array<[string, string]> = []
  for (const [key, value] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${key}` : key
    if (typeof value === 'string') leaves.push([path, value])
    else if (value && typeof value === 'object') leaves.push(...stringLeaves(value as Record<string, unknown>, path))
  }
  return leaves
}
const zhLeaves = stringLeaves(zhAssistant as Record<string, unknown>)
const enLeaves = stringLeaves(enAssistant as Record<string, unknown>)
const zhLeafKeys = zhLeaves.map(([key]) => key).sort()
const enLeafKeys = enLeaves.map(([key]) => key).sort()
yes(zhLeafKeys.join(',') === enLeafKeys.join(','),
  `中英叶子键集合相同（zh=${zhLeafKeys.length} / en=${enLeafKeys.length}）`)
const required = [
  'button', 'title', 'placeholder', 'send', 'stop', 'newChat', 'history',
  'config', 'notConfigured', 'citations', 'openManual', 'navigate', 'empty', 'error',
]
const missing = required.filter((k) => !zhKeys.includes(k))
yes(missing.length === 0, missing.length === 0 ? '必备键齐全' : `缺键：${missing.join(', ')}`)
const badZh = zhLeaves.filter(([, value]) => !value.trim()).map(([key]) => key)
const badEn = enLeaves.filter(([, value]) => !value.trim()).map(([key]) => key)
yes(badZh.length === 0, badZh.length === 0 ? '中文文案均非空' : `中文空值：${badZh.join(', ')}`)
yes(badEn.length === 0, badEn.length === 0 ? '英文文案均非空' : `英文空值：${badEn.join(', ')}`)
const cjkInEn = enLeaves
  .filter(([, value]) => /[㐀-䶿一-鿿豈-﫿]/.test(value))
  .map(([key]) => key)
yes(cjkInEn.length === 0, cjkInEn.length === 0 ? '英文文案无中文残留' : `英文里混了中文：${cjkInEn.join(', ')}`)

console.log('\n== 历史浮层化 + 首开新会话（spec D/A，2026-11-04）==')
// spec §5.4：历史从并排 flex 子项改为 .ai-content 内的绝对定位浮层，
// 开/关不改变聊天区宽度（验收 2/3）。
yes(/historyOpen = ref\(false\)/.test(dockCode), '历史默认关闭（首开=新会话）')
yes(/v-if="historyOpen"[\s\S]{0,60}class="ai-history-overlay"/.test(dockCode), '浮层 v-if + overlay 类名')
// 点历史条目后浮层必须自动关闭：绝对定位浮层会一直盖住刚切进来的会话，
// 只切 session 不关层 = 用户以为没点中（2026-11-04 实测）。
yes(/function onSelectConversation\(id: number\)[\s\S]{0,600}historyOpen\.value = false/.test(dockCode),
  '选中会话后自动关闭历史浮层')
const overlayCss = dock.match(/\.ai-history-overlay\s*\{([^}]*)\}/s)?.[1] ?? ''
yes(/position:\s*absolute/.test(overlayCss), '浮层绝对定位（不参与 flex 分配）')
yes(/inset:\s*0/.test(overlayCss), '浮层 inset:0（覆盖聊天区，窄屏同型）')
const contentCss = dock.match(/\.ai-content\s*\{([^}]*)\}/s)?.[1] ?? ''
yes(/position:\s*relative/.test(contentCss), '.ai-content 是定位上下文')
// spec §5.1：首开不再自动载最近会话——欢迎态是第一屏
const storeCode = read('src/stores/assistant.ts')
yes(!/const latest = conversations\.value\[0\]/.test(storeCode), 'bootstrap 不自动载最近会话')

console.log('\n== 欢迎态四能力卡（spec A，2026-11-04）==')
yes(/welcomeCapProject/.test(dockCode) && /welcomeCapTemplate/.test(dockCode)
  && /welcomeCapDebug/.test(dockCode) && /welcomeCapBatch/.test(dockCode),
  '欢迎态四能力卡走 i18n 键')
yes(!/quickCreateProject|quickAddApi|quickCreateTemplate/.test(dockCode), '旧三按钮已移除')

console.log('\n== 删 Tasks 页签 + store taskId 通道（spec §5.1/§5.3，2026-11-04）==')
yes(!/session-modes/.test(dockCode) && !/tasksTab/.test(dockCode), '无 Chat/Tasks 页签')
yes(!/viewMode/.test(dockCode), 'viewMode 状态已删除')
yes(!/AiAssistantTaskFeed/.test(dockCode), 'dock 不再引用 TaskFeed')
const storeCode4 = read('src/stores/assistant.ts')
// Task 8（权限计划）：toChatItem 已抽到零依赖纯模块（Node 守卫可直跑），
// 形状断言随实现搬家；判定本身不放宽——仍是精确赋值形状，防子串假绿。
const chatItemModule = read('src/utils/assistantChatItem.ts')
yes(/taskId:\s*number\s*\|\s*null/.test(storeCode4), 'ChatItem 带 taskId')
yes(/taskId:\s*typeof meta\.workflow_task_id === 'number' \? meta\.workflow_task_id : null/.test(chatItemModule),
  'toChatItem 从 meta.workflow_task_id 恢复 taskId（纯模块精确赋值形状）')

console.log('\n== 规划前置路由 + 处理中气泡（spec §5.5，2026-11-04）==')
// submit 函数体（全部下列断言的公共提取）：优先用后面的注释锚点，避免
// 正则提前截断。
const submitBody = dockCode.match(/async function submit\(\)\s*\{[\s\S]*?\n\}\n\n\/\/ 下拉数据的请求序号/)?.[0]
  ?? dockCode.match(/async function submit\(\)[\s\S]*?\n\}/)?.[0] ?? ''
// 任务分支判据 = 「后端建了任务」（task != null），不是「有步骤」：
// 0 步+必填澄清时后端走落库路径（needs_clarification 任务），按步数判
// 会让它落进 SSE 分支，澄清问题对用户不可达（final review I-2）。
// M-4：结构定位（indexOf 段序）替代字符距离窗口——submit 提取子函数或
// 行数变化时，{0,1200} 窗口会假红；段序断言只依赖相对位置。
const taskBranchIdx = submitBody.indexOf('if (result.task != null)')
const elseIdx = submitBody.indexOf('} else {', taskBranchIdx)
const sendIdx = submitBody.indexOf('store.send(text', elseIdx)
yes(taskBranchIdx >= 0 && elseIdx > taskBranchIdx && sendIdx > elseIdx,
  'submit 分流：task!=null→步骤卡（含 0 步+澄清），else（task=null）→SSE')
// 0 步分支 send 后要刷新历史：submit 在 send 之前回写了 conversationId，
// send 的 onDone 判据 created 恒 false，不会自己刷新——首开欢迎态问 0 步
// 问题后，历史浮层里看不到刚建的会话（final review M-1）。
const elseBlock = elseIdx >= 0 ? submitBody.slice(elseIdx, submitBody.indexOf('} catch {')) : ''
yes(/store\.send\(text/.test(elseBlock) && /refreshConversations/.test(elseBlock),
  '0 步分支 send 后刷新历史（新会话立即可见）')
// /v2/plan 的明确拒绝分支：服务端已落库用户消息与固定回答，前端必须
// 直接收敛「分析中」气泡，不能落进 generation/0-step 兜底再转 /stream。
const boundaryIdx = elseBlock.indexOf('if (boundary)')
const deniedIdx = elseBlock.indexOf('else if (denied.length > 0)')
const boundaryBlock = boundaryIdx >= 0 && deniedIdx > boundaryIdx
  ? elseBlock.slice(boundaryIdx, deniedIdx)
  : ''
yes(boundaryIdx >= 0 && deniedIdx > boundaryIdx
  && /pending\.content = boundary/.test(boundaryBlock)
  && /refreshConversations/.test(boundaryBlock),
  '边界分支先于权限/SSE，直接渲染服务端边界文案')
yes(boundaryBlock !== '' && !/store\.send\(text/.test(boundaryBlock),
  '边界分支不转 /stream（同一问题不再发第二遍）')
// plan 在途切会话作废：newChat/selectConversation 必须推进 planSeq，
// plan 返回后校验序号才落地——否则「分析中」1-4s 窗口内点新会话，
// 旧任务的摘要卡/旧问题的 SSE 回答会串进新会话（final review I-1）。
yes(/const seq = \+\+planSeq/.test(dockCode), 'submit 发起时取 planSeq 序号')
// plan 返回后（try）与 catch 各有一次落地前校验——两处独立钉死。只查
// 「存在 seq !== planSeq」会被另一处骗过（变异实证：删 try 内那处，
// catch 的实例仍命中正则，假绿）。
const tryPart = submitBody.slice(0, submitBody.indexOf('} catch {'))
yes(/result\.task == null && !result\.boundary/.test(tryPart),
  'plan 在途切会话时，边界回答不回填草稿（服务端已落库）')
const catchPart = submitBody.slice(submitBody.indexOf('} catch {'))
const discardAt = tryPart.search(/if \(seq !== planSeq\) \{/)
const discardReturn = discardAt >= 0 ? tryPart.indexOf('return', discardAt) : -1
const resultAt = tryPart.indexOf('result.conversation_id')
yes(discardAt >= 0 && discardReturn > discardAt && resultAt > discardReturn,
  'plan 返回后序号不符即丢弃（try 落地前校验，先 return 再回写）')
yes(/if \(!draft\.value\) draft\.value = text\s*\n\s*if \(seq !== planSeq\) return/.test(catchPart),
  'catch 先回填草稿，再按序号丢弃（切走也不丢输入）')
// 分函数钉死两处作废点：只查「存在 planSeq++」会被单点命中骗过
// （变异实证：删掉 startNewChat 的作废点后 selectConversation 仍在，
// 断言假绿）。
const newChatBody = dockCode.match(/function startNewChat\(\)\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
const selectBody = dockCode.match(/function onSelectConversation\([^)]*\)\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
yes(newChatBody.includes('planSeq++'), 'startNewChat 作废在途 plan（推进 planSeq）')
yes(selectBody.includes('planSeq++'), 'onSelectConversation 作废在途 plan（推进 planSeq）')
yes(/result\.conversation_id/.test(dockCode), 'plan 返回后回写 conversationId')
yes(/aiAssistant\.analyzing/.test(dockCode), '处理中气泡走 i18n（analyzing）')

console.log('\n== 加载胶囊（2026-11-16 用户反馈）==')
// 必须吃剥离注释后的源码：真实 UI 删掉、只留含关键字的 HTML 注释时，
// 直接对原文断言会 157/157 假绿（T1 审计 F3 变异实证）。
const messageCode = bubbleCode
// 只认模板里的加载块本体：`message.loadingText` 在 computed 里也有、
// `ai-loading-spinner` 在 CSS 里也有，全文关键字匹配会在 UI 被删后假绿。
const loadingBlock = messageCode.match(
  /<div v-if="isLoading" class="ai-loading"[\s\S]*?<\/div>/,
)?.[0] ?? ''
yes(
  loadingBlock !== '' && /message\.loadingText/.test(loadingBlock) && /ai-loading-spinner/.test(loadingBlock),
  'AssistantMessage 的加载块用 loadingText 渲染 spinner 胶囊',
)
yes(
  /role="status"/.test(loadingBlock) && /aria-live="polite"/.test(loadingBlock),
  '加载胶囊对读屏播报状态',
)
yes(
  /v-else-if="message\.pending && !isLoading"/.test(messageCode),
  '加载胶囊存在时不再叠加 thinking 兜底文案',
)
// 空/空白帧不是正文：content 里只有空白时仍应算「未收到正文」，否则
// loadingText 还在、isLoading 却被 !content 判假，胶囊提前消失。
const loadingComputed = messageCode.match(
  /const isLoading = computed\(\(\) =>[\s\S]*?\n\)/,
)?.[0] ?? ''
yes(
  /content\.trim\(\)/.test(loadingComputed),
  '空白正文不算首包（加载胶囊不提前消失）',
)
yes(
  /v-else-if="message\.content\.trim\(\)"/.test(messageCode),
  '空白正文不渲染空 markdown 块',
)
// 特异度回归：`.ai-msg--assistant .ai-bubble`（0,3,0）会压过单独的
// `.ai-bubble--loading`（0,2,0），实测外层保留卡片底色 + 1px 边框（双层框）。
yes(
  /\.ai-msg--assistant \.ai-bubble\.ai-bubble--loading\s*\{/.test(messageCode),
  '加载态选择器压过助手气泡底色/边框（单层胶囊）',
)
yes(
  /loadingText:\s*t\('aiAssistant\.analyzing'\)/.test(dockCode),
  '规划中的乐观气泡写 loadingText（analyzing）',
)
const darkCode = stripComments(read('src/styles/dark.css'))
yes(
  /:root\[data-theme="dark"\]\s+\.ai-loading\s*\{/.test(darkCode),
  '深色主题覆盖加载胶囊',
)

console.log('\n== 滚动锚定（2026-11-16 用户反馈）==')
yes(
  /function scrollLatestUserToTop\(\)/.test(dockCode)
    && /querySelectorAll<HTMLElement>\('\.ai-msg--user'\)/.test(dockCode),
  '存在按最新用户气泡锚定的滚动函数',
)
yes(
  /function latestUserMessage\(\): ChatItem \| undefined/.test(dockCode),
  '存在最新用户消息判定函数',
)
yes(
  /last\?\.pending/.test(dockCode) || /lastMessage\?\.pending/.test(dockCode),
  '滚动前检查最后一条是 pending 助手气泡',
)
yes(
  !/store\.messages\.at\(-1\)\?\.content\.length/.test(dockCode),
  '不再按最后一条内容长度自动落底（流式增量不滚动）',
)
// 分支级断言：只查函数/关键字是否存在，删掉 else-if 落底分支仍会全绿
// （T1 审计 F3 变异实证）。watcher 体按首尾锚点截取，再按段序钉两条调用。
const scrollWatch = dockCode.match(
  /watch\(\s*\(\) => \[store\.messages\.length, latestUserMessage\(\)\] as const,[\s\S]*?previousLatestUser = latest/,
)?.[0] ?? ''
const pendingBranchIdx = scrollWatch.indexOf('last?.pending')
const anchorCallIdx = scrollWatch.indexOf('scrollLatestUserToTop', pendingBranchIdx)
const historyBranchIdx = scrollWatch.indexOf('latest !== previousLatestUser')
const bottomCallIdx = scrollWatch.indexOf('scrollToBottom', historyBranchIdx)
yes(pendingBranchIdx >= 0 && anchorCallIdx > pendingBranchIdx,
  '新提问分支真的调用用户气泡锚定（不是只声明函数）')
yes(historyBranchIdx > pendingBranchIdx && bottomCallIdx > historyBranchIdx,
  '历史载入/非 pending 分支真的调用落底（删分支即红）')
// 第二问规划落地时旧任务卡从展开折叠，上方内容缩短会把已锚定的提问顶出
// 可视区（实测 d 从 +12 变 0，另一跑 -19）。任务分支必须在焦点切换后
// 再锚一次，且不能改成落底。
const taskBranch = taskBranchIdx >= 0 && elseIdx > taskBranchIdx
  ? submitBody.slice(taskBranchIdx, elseIdx)
  : ''
const focusIdx = taskBranch.indexOf('currentTaskId.value = result.task.id')
const reanchorIdx = taskBranch.indexOf('nextTick(scrollLatestUserToTop)', focusIdx)
yes(focusIdx >= 0 && reanchorIdx > focusIdx,
  '任务落地后重新锚定提问（旧卡折叠不把提问顶出视野）')

// 任务分支不得重拉服务端消息（spec §5.5 消息同步契约）
yes(submitBody.length > 0 && !/selectConversation/.test(submitBody), '任务分支不 selectConversation（不重拉消息）')

console.log('\n== 孤儿键与死代码清理（final review M-2，2026-11-04）==')
// 页签删除（spec §5.1）与 TaskFeed 删除（spec §5.3）留下的键不该继续
// 存在于任何一侧——i18n-key-usage 只查「用到的必须有定义」，不查反向，
// 孤儿键会静默累积。
const orphanKeys = ['chatTab', 'tasksTab', 'v2Title', 'refreshTasks', 'noV2Tasks']
const zhOrphans = orphanKeys.filter((k) => k in (zhAssistant as Record<string, unknown>))
const enOrphans = orphanKeys.filter((k) => k in (enAssistant as Record<string, unknown>))
yes(zhOrphans.length === 0 && enOrphans.length === 0,
  `孤儿 i18n 键已清（zh 残留：${zhOrphans.join(',') || '无'} / en 残留：${enOrphans.join(',') || '无'}）`)
// Task 5：同会话多任务摘要条把 listV2Tasks 重新接回真实调用（不再是 TaskFeed
// 删除后遗留的死代码）；只允许由 dock 的列表轮询消费。
yes(/export async function listV2Tasks/.test(read('src/api/aiAssistantV2.ts'))
  && /listV2Tasks\(/.test(dock),
  'listV2Tasks 是摘要条实际使用的 API（不再是死代码）')

console.log('\n== 下拉层级、模型展示与输入框高度（2026-11-06 实测）==')
// Element Plus 的 dropdown popper teleport 到 body，默认 z-index 2000+；
// .ai-dock 是 3000，菜单会开在面板背后，用户看到的是「点击没反应」。
yes(
  // 空列表时下拉被 v-else 接管，ref 前可以带其它属性；判据只守住
  // 「同一个 el-dropdown 同时带 ref 与 popper-class」这个行为。
  /<el-dropdown ref="modelDropdownRef"[^>]*popper-class="ai-dock-popper ai-model-popper"/.test(dock),
  '模型下拉挂 ai-dock-popper（抬到面板之上）',
)
yes(
  /:global\(\.ai-model-popper \.el-dropdown-menu\)\s*\{[^}]*max-height:\s*min\(247px,\s*calc\(100dvh - 96px\)\)[^}]*overflow-y:\s*auto/s.test(dock),
  '模型下拉菜单最多约 8 行并在菜单内部滚动，不再把弹层撑到视口底部',
)
yes(
  /<el-dropdown trigger="click" popper-class="ai-context-menu ai-dock-popper"/.test(dock),
  '上下文下拉挂 ai-dock-popper（抬到面板之上）',
)
yes(
  (dock.match(/:popper-options="\{ strategy: 'fixed' \}"/g) ?? []).length === 2,
  '两个下拉都用 fixed 定位（页面滚动时菜单不会跑到视口外）',
)
const dockZ = Number(/\.ai-dock\s*\{[^}]*?\bz-index:\s*(\d+)/.exec(dock)?.[1] ?? NaN)
const popperZ = Number(
  /:global\(\.ai-dock-popper\)\s*\{[^}]*?\bz-index:\s*(\d+)\s*!important/
    .exec(dock)?.[1] ?? NaN,
)
yes(
  Number.isFinite(dockZ) && Number.isFinite(popperZ) && popperZ > dockZ,
  `ai-dock-popper 的 z-index 必须高于 .ai-dock（实测 ${popperZ} > ${dockZ}）`,
)
yes(
  /:global\(\.ai-dock-popper\)\s*\{[^}]*max-width:\s*calc\(100vw - 24px\)[^}]*overflow-y:\s*auto/.test(dock),
  '下拉 popper 限制在视口宽度内并允许内部滚动',
)
yes(
  /@supports\s*\(height:\s*100dvh\)[\s\S]{0,160}max-height:\s*calc\(100dvh - 24px\)/.test(dock),
  '下拉 popper 在动态视口下限制最大高度',
)
// 触发按钮原来只有内容宽度（实测 61.9px，只显示「S...」）；铺满行宽后
// 模型 ID 才看得全，完整配置名放 title。
yes(
  /\.model-trigger\s*\{[^}]*\bwidth:\s*100%;[^}]*max-width:\s*100%/.test(dock),
  '模型触发按钮铺满可用宽度',
)
yes(
  /\.ai-model-row :deep\(\.el-dropdown\)\s*\{[^}]*flex:\s*1 1 auto[^}]*min-width:\s*0/.test(dock),
  '模型下拉容器参与 flex 拉伸（只给按钮 width:100% 不够）',
)
yes(
  /const selectedModelLabel = computed\(\(\) => \{[\s\S]{0,420}?return selected \? selected\.model/.test(dockCode),
  '模型触发按钮优先显示模型 ID，而不是可能很长的配置名',
)
yes(
  /const selectedModelTitle = computed\(\(\) => \{[\s\S]{0,420}?\$\{selected\.name\} · \$\{selected\.model\}/.test(dockCode),
  '完整「配置名 · 模型」保留在 title',
)
yes(
  /<button class="model-trigger"[^>]*:title="selectedModelTitle"/.test(dock),
  '模型按钮模板真的绑定了 title（只在 computed 里实现不算）',
)
yes(
  /<span>\{\{ selectedModelLabel \}\}<\/span>/.test(dock),
  '模型按钮模板真的渲染 selectedModelLabel',
)
// 2026-11-16 用户要求：顶栏操作顺序为 新增 → 历史 → 设置 → 关闭。
{
  const actsAt = dock.indexOf('class="ai-head-acts"')
  const actsEnd = dock.indexOf('</div>', actsAt)
  const acts = actsAt >= 0 && actsEnd > actsAt ? dock.slice(actsAt, actsEnd) : ''
  // 逐个按钮配对 aria-label 与 click：只比文本下标会在互换 @click 时假绿。
  const buttons = [...acts.matchAll(/<button\b[^>]*>/g)].map((m) => m[0])
  const pairs: [string, string][] = [
    ['newChat', 'startNewChat()'],
    ['history', 'toggleHistory'],
    ['permissionsMenu', 'openPermissions'],
    ['close', 'store.closeAssistant()'],
  ]
  yes(
    buttons.length === pairs.length
      && pairs.every(([key, fn], i) =>
        buttons[i].includes(`aiAssistant.${key}`) && buttons[i].includes(fn)),
    '顶栏按钮顺序与行为：新增 → 历史 → 设置 → 关闭（label 与 click 同钮配对）',
  )
}
// 2026-11-16 用户要求：空会话不显示「新增会话」，产生实际内容后才出现。
yes(
  /<button v-if="store\.messages\.length"[^>]*:aria-label="t\('aiAssistant\.newChat'\)"/.test(dock),
  '新增会话按钮仅在当前会话有消息后显示（空态不给无效入口）',
)
// 2026-11-16 用户要求：列表项单行展示（超长省略 + 悬停跑马灯），
// 「当前默认 / 系统」从右侧文字 tag 改成最前面的图标。
const optionStart = dock.indexOf('class="ai-model-option"')
const marksAt = dock.indexOf('ai-model-marks', optionStart)
const optionTextAt = dock.indexOf('ai-model-option-text', optionStart)
yes(
  optionStart > -1 && marksAt > optionStart && optionTextAt > marksAt,
  '模型项：状态图标在前、名称文本在后',
)
yes(
  /class="ai-model-option"[\s\S]{0,900}@mouseenter="startModelMarquee"[\s\S]{0,200}@focusin="startModelMarquee"/.test(dock)
    && /@mouseleave="stopModelMarquee"[\s\S]{0,200}@focusout="stopModelMarquee"/.test(dock),
  '模型项同时接鼠标悬停与键盘聚焦触发跑马灯，离开/失焦即停',
)
yes(
  /<el-icon v-if="item\.is_effective_default"><CircleCheck \/><\/el-icon>/.test(dock)
    && /<el-icon v-if="item\.scope === 'system'"><Monitor \/><\/el-icon>/.test(dock),
  '「当前默认 / 系统」用图标表达，且都在名称最前面',
)
// 2026-11-16 用户要求：默认对勾与系统显示器必须是上下对齐的两列，
// 不能因为某行没有对勾就让显示器图标贴左、有对勾的行被推到右侧。
// 断言按「槽位结构」而不是某一种属性顺序：只看 v-if 紧跟 <span 会漏掉
// class-first / <template v-if> / v-show 三种等价绕过（审计给出的反例）。
{
  const marksStart = dock.indexOf('class="ai-model-marks"')
  const systemAt = dock.indexOf('ai-model-mark is-system', marksStart)
  const marksEnd = dock.indexOf('</span>', systemAt)
  const marksBlock = marksStart >= 0 && systemAt > marksStart && marksEnd > systemAt
    ? dock.slice(marksStart, marksEnd)
    : ''
  const slots = [...marksBlock.matchAll(/<span\b([^>]*)>/g)]
    .map((m) => m[1])
    .filter((attrs) => /class="ai-model-mark (?:is-default|is-system)"/.test(attrs))
  const unconditional = slots.every((attrs) => !/\bv-(?:if|else|else-if|show|for)\b/.test(attrs))
  yes(
    slots.length === 2
      && /is-default/.test(slots[0] ?? '')
      && /is-system/.test(slots[1] ?? '')
      && unconditional
      && !/<template\b/.test(marksBlock)
      && !/has-dual-marks/.test(dock),
    '默认/系统标记是恰好两个无条件槽位（default → system），系统图标恒在第二列',
  )
}
yes(
  /:global\(\.ai-model-mark\)\s*\{[^}]*justify-content:\s*center[^}]*\bwidth:\s*14px/.test(dock)
    && /:global\(\.ai-model-marks\)\s*\{[^}]*\bgap:\s*4px/.test(dock),
  '两列槽位等宽（14px + 4px gap），系统图标在所有行同一位置',
)
yes(
  !/el-tag[\s\S]{0,80}modelDefault/.test(dock)
    && !/el-tag[\s\S]{0,80}modelSystemScope/.test(dock),
  '模型项不再渲染右侧文字 tag',
)
yes(
  /:title="`\$\{item\.name\} · \$\{item\.model\}`"/.test(dock),
  '完整「配置名 · 模型」保留在 title（省略后的兜底）',
)
console.log('\n== 无可用模型时合并为空态卡（2026-11-25 重设计）==')
const noModelCard = dockCode.match(/<div v-if="noModelAvailable" class="ai-no-model">([\s\S]*?)<el-button class="ai-no-model-action"[^>]*@click="goSettings"/)?.[1] ?? ''
yes(noModelCard.length > 0, '无模型空态卡可定位（防空切片让否定断言假绿）')
yes(
  /t\('aiAssistant\.modelEmpty'\)/.test(noModelCard)
    && /t\('aiAssistant\.modelEmptyHint'\)/.test(noModelCard),
  '空态卡合并标题与创建说明',
)
yes(
  /const noModelAvailable = computed\(\(\) =>\s*modelOptionsLoaded\.value && modelOptions\.value\.length === 0,?\s*\)/.test(dockCode),
  'noModelAvailable = 加载完成且列表为空',
)
yes(/<div v-if="!noModelAvailable" class="ai-model-row">/.test(dockCode), '无模型时不渲染模型行')
yes(/<div v-if="!noModelAvailable" class="ai-context-tray">/.test(dockCode),
  '★无模型时不渲染「添加上下文」')
const loadBody = dockCode.match(/async function loadModelOptions\(\) \{([\s\S]*?)\n\}/)?.[1] ?? ''
yes(loadBody.length > 0, 'loadModelOptions 函数体可定位（防空切片让否定断言假绿）')
yes(/modelOptionsLoaded\.value = false/.test(loadBody), '请求开始先撤销空态结论')
yes(/modelOptions\.value = rows\s*\n\s*modelOptionsLoaded\.value = true/.test(loadBody),
  '成功响应且未过期后才置 loaded')
yes(
  /if \(seq !== modelOptionsSeq\) return\s*\n\s*modelOptions\.value = rows\s*\n\s*modelOptionsLoaded\.value = true/.test(loadBody),
  '★过期响应不得置 loaded（seq 检查在赋值之前）',
)
yes(/<p v-if="!noModelAvailable" class="welcome-hint">/.test(dockCode),
  '无模型时不再显示「输入需求即可开始」（与空态卡矛盾）')
yes(!/finally/.test(loadBody), '★失败不置 loaded（首次请求失败不误报「暂无可用模型」）')
yes(
  /v-if="store\.config && !store\.config\.configured && !noModelAvailable" class="ai-warn"/.test(dockCode),
  '无模型时旧警告条不再重复显示（内容已并入空态卡）',
)
yes(
  ((zhAssistant as Record<string, string>).modelEmptyHint ?? '').trim().length > 0
    && ((enAssistant as Record<string, string>).modelEmptyHint ?? '').trim().length > 0,
  'modelEmptyHint 中英文案都存在',
)
const modelTextStyle = /:global\(\.ai-model-option-text\)\s*\{([^}]*)\}/.exec(dock)?.[1] ?? ''
yes(
  /white-space:\s*nowrap/.test(modelTextStyle)
    && /text-overflow:\s*ellipsis/.test(modelTextStyle)
    && /overflow:\s*hidden/.test(modelTextStyle),
  '模型名称静止态单行省略，不再折行',
)
yes(
  /const overflow = Math\.ceil\(text\.scrollWidth - text\.clientWidth\)/.test(dockCode)
    && /if \(overflow <= 0\) \{[\s\S]{0,100}classList\.remove\('is-marquee'\)/.test(dockCode),
  '跑马灯只对真正溢出的行启动（短名不会被推着动）',
)
yes(
  /const move = Math\.min\(8, Math\.max\(0\.9, distance \/ 30\)\)/.test(dockCode)
    && /const duration = move \/ 0\.28/.test(dockCode),
  '跑马灯恒速 30px/s、单程 0.9–8s 夹逼，周期按单程占 28% 换算',
)
const clipStyle = /:global\(\.ai-model-option-clip\)\s*\{([^}]*)\}/.exec(dock)?.[1] ?? ''
const marqueeStyle = /:global\(\.ai-model-option-marquee\)\s*\{([^}]*)\}/.exec(dock)?.[1] ?? ''
yes(
  /<span class="ai-model-option-clip">[\s\S]{0,320}<span class="ai-model-option-text"/.test(dock)
    && /<span class="ai-model-option-marquee" aria-hidden="true"/.test(dock)
    && /position:\s*relative/.test(clipStyle)
    && /overflow:\s*hidden/.test(clipStyle)
    && /position:\s*absolute/.test(marqueeStyle)
    && /display:\s*none/.test(marqueeStyle)
    && /pointer-events:\s*none/.test(marqueeStyle),
  '跑马灯由绝对定位覆盖层承载位移：静止时不渲染、不进入无障碍树、真实省略号仍由静态文本负责',
)
const marqueeKeyframes = /@keyframes ai-model-marquee\s*\{([\s\S]*?)\n\}/.exec(dock)?.[1] ?? ''
yes(
  /transform:\s*translateX\(0\)/.test(marqueeKeyframes)
    && /transform:\s*translateX\(calc\(-1 \* var\(--ai-model-marquee-distance/.test(marqueeKeyframes)
    && !/text-indent/.test(marqueeKeyframes),
  '位移只走 transform（合成层，不触发布局），不回退到 text-indent',
)
yes(
  /0%, 22% \{ transform:translateX\(0\); \}/.test(marqueeKeyframes)
    && /50%, 72% \{ transform:translateX\(calc\(-1 \* var\(--ai-model-marquee-distance/.test(marqueeKeyframes),
  '两端极点各停 22% 周期（2026-11-16 用户再次要求极点多停一会）',
)
yes(
  /color:transparent/.test(hoverMedia)
    && /\.ai-model-option\.is-marquee:hover \.ai-model-option-marquee[\s\S]{0,320}animation:ai-model-marquee var\(--ai-model-marquee-duration, [\d.]+s\) linear infinite/.test(hoverMedia),
  '悬停/聚焦用恒速 linear 循环，且动画与防重影都真在 hover 媒体查询内',
)
yes(
  /display:none;\s*animation:none/.test(reducedMedia)
    && /color:inherit/.test(reducedMedia),
  '减少动态偏好：覆盖层不显示、动画关闭、文字恢复（不只 animation:none）',
)
yes(
  /display:none;\s*animation:none/.test(forcedColorsMedia)
    && /color:inherit/.test(forcedColorsMedia),
  '强制色模式关闭覆盖层并恢复文字色（transparent 会被系统强制成可见色）',
)
yes(
  /\.ai-model-option\)\s*\{\s*width:100%;/.test(shortViewportMedia),
  '极短视口 popper 拉满宽时模型项跟随全宽（消除右侧不可点击死区）',
)
yes(
  /@media \(hover: none\)[\s\S]{0,220}white-space:normal/.test(dock),
  '触摸设备折行展示完整名称（跑马灯不可达时的替代）',
)
// 用户 2026-11-06 要求去掉字数统计：3 行起步、最多 6 行自动增高。
yes(
  /:autosize="\{ minRows: 3, maxRows: 6 \}"/.test(dock),
  '输入框 3 行起步、最多自增到 6 行',
)
yes(
  /\.ai-composer :deep\(\.el-textarea__inner\)\s*\{[^}]*min-height:\s*64px;[^}]*border:\s*0/.test(dock),
  '输入框与按钮共用一个圆角框，textarea 自身无边框',
)
yes(
  /\.ai-composer :deep\(\.el-textarea__inner\)\s*\{[^}]*box-shadow:\s*none !important/.test(dock),
  'textarea 内阴影已去掉（theme.css 的 inset 阴影不能留）',
)
yes(
  /\.ai-composer-actions\s*\{[^}]*flex-wrap:\s*wrap[^}]*justify-content:\s*flex-end/.test(dock)
    && !/\.ai-composer-actions\s*\{[^}]*position:\s*absolute/.test(dock),
  '操作区在输入框内底部流动排列，不遮挡正文；多图可换行',
)
const composerStart = dock.indexOf('<div class="ai-composer">')
const actionsStart = dock.indexOf('<div class="ai-composer-actions">', composerStart)
const inputStart = dock.indexOf('<el-input', composerStart)
const thumbStart = dock.indexOf('class="ai-composer-thumb"', actionsStart)
const pickStart = dock.indexOf('class="ai-composer-icon"', actionsStart)
const sendStart = dock.lastIndexOf('class="ai-composer-send"')
/** 从指定的 <div 开始按标签配对找到闭合位置，锁住「在 composer 内」。 */
function matchingDivEnd(src: string, openAt: number): number {
  const re = /<div\b|<\/div>/g
  re.lastIndex = openAt
  let depth = 0
  for (let m = re.exec(src); m; m = re.exec(src)) {
    if (m[0] === '</div>') {
      depth -= 1
      if (depth === 0) return m.index
    } else {
      depth += 1
    }
  }
  return -1
}
const composerEnd = matchingDivEnd(dock, composerStart)
const actionsEnd = matchingDivEnd(dock, actionsStart)
yes(
  composerStart >= 0 && composerEnd > composerStart
    && inputStart > composerStart && actionsStart > inputStart
    && actionsEnd > actionsStart && actionsEnd < composerEnd,
  '输入框内有一个位于底部的操作区',
)
yes(
  thumbStart > actionsStart && pickStart > thumbStart && sendStart > pickStart && sendStart < composerEnd,
  '缩略图、图片按钮依次位于发送按钮左侧，且都在输入框内',
)
yes(
  /\.ai-composer-send\s*\{[^}]*width:\s*32px;[^}]*border-radius:\s*50%;[^}]*background:\s*var\(--mp-color-text-primary\)/.test(dock),
  '发送按钮是 32px 反色圆形（石墨图纸，不再用亮蓝）',
)
const sendButtonStart = dock.lastIndexOf('<button', sendStart)
const sendButtonText = dock
  .slice(sendButtonStart, dock.indexOf('</button>', sendStart))
  .replace(/<[^>]*>/g, '')
  .trim()
yes(
  /<el-icon[^>]*><ArrowUpBold \/><\/el-icon>/.test(dock.slice(sendStart, composerEnd))
    && sendButtonText === '',
  '发送按钮只含图标，不带文字',
)
yes(
  dock.indexOf('<Picture />', composerStart) > actionsStart
    && dock.indexOf('<Picture />', composerStart) < composerEnd,
  '图片入口只在输入框操作区内（左侧大按钮不再存在）',
)
yes(
  !/class="ai-image-strip"/.test(dock) && !/class="ai-image-pick"/.test(dock),
  '旧缩略图条和旧大上传按钮类名已移除',
)
yes(
  /\.ai-composer-thumb-remove\s*\{[^}]*width:\s*16px;[^}]*height:\s*16px/.test(dock),
  '缩略图删除按钮至少 16px，移动端可点',
)
// 视口高度不足 420px（横屏手机/软键盘）时，头部+3 行输入框会超过面板；
// 让面板自身滚动，输入区才不会被 overflow:hidden 裁掉。
yes(
  /@media\(max-height:420px\)\s*\{[\s\S]{0,160}\.ai-panel\s*\{[^}]*overflow-y:\s*auto/.test(dock),
  '短视口下助手面板可滚动，输入区不被裁切',
)
yes(
  /@media\(max-height:420px\)[\s\S]{0,400}:global\(\.ai-dock-popper\)\s*\{[\s\S]{0,220}top:\s*12px !important[\s\S]{0,220}left:\s*12px !important/.test(dock),
  '短视口下下拉变成贴顶面板，不会被 popper 定位到视口外',
)

console.log('\n== 组件零中文硬编码 ==')
const baseline = JSON.parse(read('scripts/i18n-cjk-baseline.json')) as Record<string, number>
for (const p of [
  'src/components/assistant/AiAssistantDock.vue',
  'src/components/assistant/AssistantMessage.vue',
]) {
  yes(!(p in baseline), `${p} 不在 CJK 基线里（中文字符串数必须为 0）`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
