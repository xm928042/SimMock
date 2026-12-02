/**
 * 权限浮层 / 提示卡守卫（Task 8）。
 *
 * 钉四件事：
 *   1. 浮层四行开关真的接 store.saveAIPermissions（继续走 putAIPermissions），
 *      没有「全部开启」或批量关闭；头部入口顺序 [新建][历史][齿轮][关闭]。
 *   2. Dock 的 task=null 三分支：权限拒绝分支保留本地用户气泡/图片、清 pending，
 *      且**不得** store.send / dropLocal；generation 分支与既有 0-step 兜底仍发
 *      /stream（pageState + generationHint 不丢）。
 *   3. AssistantMessage / TaskStepCard / 混合任务的提示卡都接线。
 *   4. 旧 SQL 助手入口确已不存在（transition-only BankOpDialog 不改）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-permissions-overlay.test.mts
 */
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { compileTemplate, parse as parseSfc } from '@vue/compiler-sfc'

import { bodyOf, ifBlocks, matchBrace, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const exists = (p: string) => existsSync(`${root}${p}`)
const clean = (src: string) => stripComments(src)

const dockRaw = read('src/components/assistant/AiAssistantDock.vue')
const dock = clean(dockRaw)
const overlayRaw = read('src/components/assistant/AiPermissionsOverlay.vue')
const overlay = clean(overlayRaw)
const card = clean(read('src/components/assistant/PermissionDeniedCard.vue'))
const bubble = clean(read('src/components/assistant/AssistantMessage.vue'))
const step = clean(read('src/components/assistant/TaskStepCard.vue'))
const store = clean(read('src/stores/assistant.ts'))
const api = read('src/api/aiAssistant.ts')
const v2 = read('src/api/aiAssistantV2.ts')
const zh = read('src/locales/zh-CN/aiAssistant.ts')
const en = read('src/locales/en/aiAssistant.ts')
const pkg = read('package.json')

/** 取 `if (cond) { ... } else { ... }` 两段正文（不存在返回 null）。 */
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

console.log('\n== 1) 组件存在且浮层结构正确 ==')
yes(overlayRaw.length > 0, 'AiPermissionsOverlay.vue 存在')
yes(card.length > 0, 'PermissionDeniedCard.vue 存在')
yes(/class="[^"]*ai-history-overlay[^"]*"/.test(overlay), '浮层复用 .ai-history-overlay')
yes(/v-for="row in ROWS"/.test(overlay), '四行开关来自 rows 枚举')
for (const flag of ['allow_create', 'allow_update', 'allow_delete', 'allow_datasource_query']) {
  yes(overlay.includes(flag), `浮层绑定 ${flag}`)
}
yes(/highlightedPermissions/.test(overlay), '浮层渲染高亮动作')
yes(/store\.saveAIPermissions\(/.test(overlay), '浮层保存走 store.saveAIPermissions')
yes(/saveAIPermissions\(|putAIPermissions\(/.test(store) && /putAIPermissions\(/.test(store),
  'store 保存真的调用 putAIPermissions')
// F1 回归：仅检查源码里存在 saveAIPermissions 会被「返回闭包但 Vue 丢弃」骗过；
// 必须看真编译产物：update:modelValue 的处理器要把 $event 传给 onRowToggle。
const overlaySfc = parseSfc(overlayRaw)
const overlayTemplateCode = compileTemplate({
  source: overlaySfc.descriptor.template?.content ?? '',
  filename: 'AiPermissionsOverlay.vue',
  id: 'ai-permissions-overlay-guard',
}).code
const switchHandler = overlayTemplateCode
  .split('\n')
  .find((line) => line.includes('onUpdate:modelValue')) ?? ''
yes(
  /onRowToggle\([^)]*\$event\)/.test(switchHandler),
  `开关事件把 $event 传真给 onRowToggle（实际 ${switchHandler.trim() || '未找到'}）`,
)
yes(
  /:disabled="store\.permissionsSaving"/.test(overlay),
  '保存期间禁用开关，避免并发 PUT 丢切换',
)
for (const [action, risk] of [
  ['create', 'low'],
  ['update', 'medium'],
  ['delete', 'high'],
  ['datasource_query', 'medium'],
] as const) {
  yes(
    new RegExp(`action:\\s*'${action}'[\\s\\S]{0,300}?risk:\\s*'${risk}'`).test(overlay),
    `${action} 风险标注为 ${risk}`,
  )
}
yes(!/permissionDisableAll|全部关闭|Disable all/.test(overlayRaw), '浮层没有批量关闭动作')
yes(!/全部开启|Enable all|permissionEnableAll|permissionDisableAll/.test(overlayRaw + zh + en),
  '浮层与双语目录没有批量开关文案键')
for (const key of [
  'permissionsTitle', 'permissionsHint', 'permissionActionCreate', 'permissionActionUpdate',
  'permissionActionDelete', 'permissionActionDatasourceQuery', 'permissionRiskLowMedium',
  'permissionRiskMedium', 'permissionRiskHigh', 'permissionOpenSettings',
  'permissionsSaveFailed', 'permissionDeniedCreate',
  'permissionDeniedUpdate', 'permissionDeniedDelete', 'permissionDeniedDatasourceQuery',
]) {
  yes(zh.includes(`${key}:`) && en.includes(`${key}:`), `双语键 ${key} 存在`)
}

console.log('\n== 2) Dock 头部入口顺序与浮层挂载 ==')
const orderKeys = [
  'aiAssistant.newChat',
  'aiAssistant.history',
  'aiAssistant.permissionsMenu',
  'aiAssistant.close',
]
const orderIdx = orderKeys.map((key) => dock.indexOf(`t('${key}')`))
yes(orderIdx.every((idx) => idx >= 0), '四个头部入口都走 i18n')
yes(
  orderIdx.every((idx, i) => i === 0 || idx > orderIdx[i - 1]),
  `头部顺序为 [新建][历史][齿轮][关闭]（实际 ${orderIdx.join(' < ')}）`,
)
yes(/<AiPermissionsOverlay\b/.test(dock), 'Dock 渲染 AiPermissionsOverlay')
yes(/store\.openAssistantPermissions\(/.test(dock), 'Dock 入口调用 openAssistantPermissions')

console.log('\n== 3) task=null 三分支（P1-1）==')
const denied = ifElseBodies(dock, 'denied.length > 0')
yes(!!denied, '能定位权限拒绝分支（防扫描失配假绿）')
if (denied) {
  yes(/pending\.pending\s*=\s*false/.test(denied.then), '权限拒绝分支清 pending')
  yes(
    /pending\.permissionDenied\s*=\s*permissionActionsFrom\(result\.permission_denied\)\s*\?\?\s*\[\]/.test(
      denied.then,
    ),
    '权限拒绝分支本地渲染卡数据（白名单过滤）',
  )
  yes(!/store\.send\(/.test(denied.then), '权限拒绝分支不调用 store.send')
  yes(!/dropLocal\(/.test(denied.then), '权限拒绝分支不调用 dropLocal')
  yes(!!denied.else, '权限拒绝分支有 else（generation / 既有 0-step）')
  if (denied.else) {
    yes(/dropLocal\(\)/.test(denied.else), 'else 分支保留 dropLocal()')
    yes(
      /store\.send\(text,\s*selectedModelId\.value,\s*\{/.test(denied.else),
      'else 分支仍 store.send(text, model, opts)',
    )
    yes(/pageState:\s*pageStateRecord/.test(denied.else), 'else 分支保留 pageState')
    yes(/generationHint/.test(denied.else), 'else 分支保留 generationHint')
    const capabilityIdx = denied.else.indexOf("capability === 'generate_template'")
    const dropIdx = denied.else.indexOf('dropLocal()')
    const sendIdx = denied.else.indexOf('store.send(text')
    yes(
      capabilityIdx >= 0 && capabilityIdx < dropIdx && dropIdx < sendIdx,
      'generation 判断在 dropLocal 之前、发送之前（提交后仍发 /stream）',
    )
    yes(
      /requestGenerationHint\(capability\)/.test(denied.else),
      'generation 分支仍弹补充示例浮层',
    )
  }
}
yes(
  /const denied = permissionActionsFrom\(result\.permission_denied\)\s*\?\?\s*\[\]/.test(dock),
  'denied 取值走白名单 + ?? []',
)
// F2 回归：push 裸对象后改本地变量不会触发渲染（store 内同一坑已有 reactive 注释）。
yes(
  /const pending = reactive<ChatItem>\(\{/.test(dock),
  '「分析中」气泡用 reactive 包装后再 push（裸对象改字段不触发渲染）',
)

console.log('\n== 4) 混合请求 / 提示卡接线 ==')
yes(/permission_message\?:\s*string\s*\|\s*null/.test(v2), 'planV2Task 返回带 permission_message')
yes(
  /pending\.content\s*=\s*result\.permission_message\s*\?\?\s*''/.test(dock),
  '全裁剪分支正文取 permission_message（旧响应回落空串）',
)
yes(
  /const permissionMessage = result\.permission_message \?\? ''/.test(dock)
  && /content:\s*\(result\.task\.summary \|\| result\.task\.goal\)[\s\S]{0,120}permissionMessage/.test(dock),
  '混合分支正文追加 permission_message',
)
yes(
  /permissionMessage\?:\s*string/.test(read('src/stores/assistant.ts')),
  'ChatItem 带可选 permissionMessage',
)
yes(
  /meta\.permission_message/.test(read('src/utils/assistantChatItem.ts')),
  '历史恢复读 meta.permission_message',
)
yes(
  /m\.permissionMessage[\s\S]{0,240}<PermissionDeniedCard/.test(dock),
  '混合任务分支渲染 permissionMessage（任务卡不渲染 content）',
)
const taskBranch = ifBlocks(dock).find((block) => block.cond.trim() === 'result.task != null')
yes(!!taskBranch, '任务分支可定位')
if (taskBranch) {
  yes(
    /permissionDenied:\s*permissionActionsFrom\(result\.permission_denied\)\s*\?\?\s*\[\]/.test(
      taskBranch.body,
    ),
    '混合请求的任务摘要也挂 permissionDenied',
  )
}
yes(
  /m\.taskId != null(?:(?!<\/template>)[\s\S])*<PermissionDeniedCard/.test(dock),
  '任务卡与提示卡可并列渲染',
)
yes(/<PermissionDeniedCard[\s\S]{0,120}:actions="m\.permissionDenied"/.test(dock), '任务分支传 actions')
yes(/message\.permissionDenied\.length/.test(bubble), 'AssistantMessage 按 permissionDenied.length 渲染')
yes(/<PermissionDeniedCard\b/.test(bubble), 'AssistantMessage 渲染 PermissionDeniedCard')
yes(/step\.error_code === 'ai_permission_denied'/.test(step), 'TaskStepCard 识别权限拒绝错误码')
yes(/openAssistantPermissions\(/.test(step), 'TaskStepCard 提供「去开启」')
yes(
  /step\.status === 'failed' \|\| step\.error_code === 'ai_permission_denied'/.test(step),
  '权限拒绝的 blocked 步骤也显示重试入口（后端 retry 已放行）',
)
yes(/openAssistantPermissions\(/.test(card), 'PermissionDeniedCard 的「去开启」接 store')

console.log('\n== 5) 旧 SQL 助手入口 ==')
const bankOpPath = 'src/components/workbench/BankOpDialog.vue'
yes(exists(bankOpPath), 'BankOpDialog.vue 仍存在')
if (exists(bankOpPath)) {
  const bankOp = read(bankOpPath)
  yes(!/sql\.assist|sql_assist|openAssistantPermissions/.test(bankOp),
    '旧 SQL 助手错误路径已不存在（transition-only 不改）')
}

console.log('\n== 6) store API 与失败回滚 ==')
for (const symbol of [
  'permissionsOpen', 'permissionFlags', 'highlightedPermissions', 'permissionsSaving',
  'openAssistantPermissions', 'loadAIPermissions', 'saveAIPermissions',
  'closeAssistantPermissions',
]) {
  yes(store.includes(symbol), `store 导出 ${symbol}`)
}
const saveBody = bodyOf(store, 'async function saveAIPermissions(')
const loadBody = bodyOf(store, 'async function loadAIPermissions(')
yes(saveBody.length > 0, 'saveAIPermissions 可定位')
yes(loadBody.length > 0, 'loadAIPermissions 可定位')
const awaitPutAt = saveBody.indexOf('await putAIPermissions(')
const writeFlagsAt = saveBody.indexOf('permissionFlags.value =')
yes(/await putAIPermissions\(/.test(store), '保存只在服务端返回后写状态')
yes(
  awaitPutAt >= 0 && writeFlagsAt > awaitPutAt,
  'await putAIPermissions 之后才写 permissionFlags（防乐观写）',
)
yes(/permissionFlags\.value\s*=\s*previous/.test(store), '保存失败回滚旧值')
yes(/ElMessage\.error\(/.test(store), '保存失败提示 ElMessage.error')
yes(/getAIPermissions\(/.test(store), '打开浮层读取服务端权限')
yes(/permissionsSaving\.value = true/.test(saveBody), '保存开始置 saving=true')
yes(
  /finally\s*\{[\s\S]*permissionsSaving\.value = false/.test(saveBody),
  '保存结束在 finally 清 saving=false',
)
yes(
  /permissionSeq/.test(saveBody) && /permissionSeq/.test(loadBody),
  'GET/PUT 共用请求序号，慢响应不覆盖已成功的新状态',
)
yes(
  /if \(seq !== permissionSeq\) return false/.test(saveBody),
  '过期的保存响应被丢弃（不写状态、不回滚）',
)
yes(
  /if \(seq !== permissionSeq\) return(?!\s+false)/.test(loadBody),
  '过期的读取响应被丢弃（慢 GET 不覆盖 PUT）',
)

console.log('\n== 6.1) 权限卡视觉 ==')
yes(/class="ai-permission-head"/.test(card), '权限卡有图标 + 标题头')
yes(/<WarningFilled\b/.test(card), '权限卡使用警告图标')
yes(/aria-hidden="true"/.test(card), '装饰图标对读屏隐藏')
yes(/border-radius:\s*var\(--mp-radius-md\)/.test(card), '权限卡圆角走系统 token（8px）')
yes(/background:\s*var\(--mp-color-bg-soft\)/.test(card), '权限卡用中性内嵌面')
yes(!/background:\s*var\(--mp-color-warning-soft\)/.test(card), '权限卡不再整块染 warning-soft')
yes(/font-size:\s*13px/.test(card) && /font-size:\s*12px/.test(card), '标题 13px、正文 12px')

console.log('\n== 7) 守卫已注册 ==')
for (const guard of ['ai-permissions-overlay', 'ai-permission-history']) {
  yes(pkg.includes(`scripts/${guard}.test.mts`), `${guard}.test.mts 已进 test 链`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.error('有断言失败')
  process.exit(1)
}
console.log('全部通过')
