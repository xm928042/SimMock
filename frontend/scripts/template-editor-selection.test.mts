/**
 * Task 9 选区锚点守卫（Task 7 迁移到统一页面桥）：
 *
 * TemplateEditor 暴露 getSelectionInfo；ExampleEditor 把当前选区经 getState()
 * 放进 page_state.selection；bridge.currentState() 随请求级 page_state 发送。
 * 旧面板的一次性选区通道已随 Task 12 删除，ExampleEditor 不得再写它。
 * Monaco / textarea 的运行时行为由 Playwright / 后端集成覆盖。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(root, p), 'utf8')

let failed = 0
let passed = 0
function yes(cond: boolean, label: string): void {
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${label}`)
  if (cond) passed++
  else failed++
}

const editor = read('src/components/workbench/TemplateEditor.vue')
const example = read('src/components/workbench/ExampleEditor.vue')
const bridge = read('src/stores/assistantPageBridge.ts')
const streamApi = read('src/api/aiAssistant.ts')
const planApi = read('src/api/aiAssistantV2.ts')
const store = read('src/stores/assistant.ts')

// ---- 1. TemplateEditor：defineExpose 含 getSelectionInfo，双分支返回形状 ----
yes(
  /function getSelectionInfo\(\):\s*\{\s*start:\s*number,\s*end:\s*number,\s*text:\s*string\s*\}\s*\|\s*null/.test(editor),
  'TemplateEditor.getSelectionInfo 声明（返回 {start,end,text}|null）',
)
yes(
  /defineExpose\(\{[^}]*getSelectionInfo/s.test(editor),
  'defineExpose 含 getSelectionInfo',
)
yes(
  /model\.getOffsetAt\(sel\.getStartPosition\(\)\)/.test(editor)
    && /model\.getValueInRange\(sel\)/.test(editor),
  'Monaco 分支取偏移与选区文本',
)
yes(
  /ta\.selectionStart/.test(editor) && /taText\.value\.slice\(s,\s*e\)/.test(editor),
  'textarea 分支用 selectionStart/End 取文本',
)
yes(
  /sel\.isEmpty\(\)/.test(editor) && /return null/.test(editor),
  '纯光标（空选区）返回 null',
)

// ---- 2. ExampleEditor：getState 暴露 selection；不再写旧一次性 pendingSelection ----
yes(
  /selection:\s*selection\s*\?\s*\{\s*text:\s*selection\.text\.slice\(0,\s*2000\)\s*\}\s*:\s*null/.test(example),
  'ExampleEditor.getState 把当前选区文本放进 page_state.selection（≤2000）',
)
yes(
  /activeEditor\?\.getSelectionInfo\?\.\(\)/.test(example),
  'getState 经 getSelectionInfo 实时抓选区（可选调用）',
)
yes(
  /expandEditorRef\.value\s*&&\s*expandVisible\.value/.test(example),
  '放大编辑器打开时读其选区，否则读卡内编辑器',
)
yes(
  !/onOpenAiDrawer|assistantStore\.pendingSelection/.test(example),
  'ExampleEditor 不再打开旧抽屉或写 pendingSelection',
)
yes(
  /interface TplEditorHandle \{[\s\S]*?getSelectionInfo: \(\) =>/.test(example),
  'TplEditorHandle 声明含 getSelectionInfo',
)

// ---- 3. bridge：page_state.selection 契约与请求级发送 ----
yes(
  /selection\?:\s*\{\s*text:\s*string\s*\}\s*\|\s*null/.test(bridge),
  'PageState.selection 的形状是 {text}|null',
)
yes(
  /function currentState\(/.test(bridge) && /readState\(pages\.value\[i\]\)/.test(bridge),
  'bridge.currentState 从当前 provider 的 getState 实时取状态',
)
yes(
  /page_state\?:\s*Record<string,\s*unknown>\s*\|\s*null/.test(streamApi)
    && /page_state:\s*payload\.page_state/.test(streamApi),
  '/stream 接受请求级 page_state，且只在顶层构造',
)
yes(
  /page_state\?:\s*Record<string,\s*unknown>\s*\|\s*null/.test(planApi),
  '/v2/plan 接受请求级 page_state',
)
yes(
  /page_state:\s*payload\.page_state/.test(streamApi)
    && /JSON\.stringify\(buildAssistantStreamBody\(payload/.test(streamApi),
  'buildAssistantStreamBody 把 page_state 放在 /stream 请求顶层',
)
yes(
  /selection:\s*PageSelection\s*\|\s*None/.test(read('../backend/app/services/ai_assistant/page_state.py')),
  '后端 ExampleEditorPageState 声明 selection',
)

// ---- 4. 一次性选区通道已删除；保留下来的只有 page_state + 纯函数契约 ----
yes(
  !/pendingSelection/.test(store),
  'store 不再保留一次性 pendingSelection（选区只走 page_state）',
)
const contextIife = (() => {
  const start = store.indexOf('context: (() => {')
  const end = store.indexOf('})(),', start)
  return start >= 0 && end > start ? store.slice(start, end) : ''
})()
const streamContext = read('src/utils/assistantStreamContext.ts')
yes(
  /if \(selection && resolved\.items\?\.some\([\s\S]{0,120}it => it\.client_id === selection\.client_id,[\s\S]{0,80}\)\) \{\s*return \{ \.\.\.resolved, selection \}/.test(streamContext),
  '选区 merge return 仍落在 client_id 归属条件块内（context 纯函数）',
)
const guardBlock = /if \(selection && resolved\.items\?\.some\([\s\S]*?\)\) \{([\s\S]*?)\n\s*\}/.exec(streamContext)?.[1] ?? ''
const mergeReturns = streamContext.match(/return \{\s*\.\.\.resolved,\s*selection\s*\}/g) ?? []
yes(
  !/if\s*\(\s*selection\s*\)\s*return\s*\{\s*\.\.\.resolved,\s*selection\s*\}/.test(streamContext),
  '不得用无花括号 if (selection) 早返回绕过归属校验（context 纯函数）',
)
yes(
  mergeReturns.length === 1
    && /return \{\s*\.\.\.resolved,\s*selection\s*\}/.test(guardBlock),
  'context 纯函数内只存在一条 merge return，且位于 some() 条件块内',
)
yes(
  // P1-2：IIFE 读的是 send 入口的 turnContext 快照，不得退回实时 context.value。
  /return buildAssistantStreamContext\(turnContext,\s*null,\s*opts\)/.test(contextIife),
  'store.send 的 context IIFE 复用唯一纯函数（无一次性 selection）',
)

// ---- 6. i18n：outsideChanges 文案键（zh+en 两份） ----
const zh = read('src/locales/zh-CN/aiAssistant.ts')
const en = read('src/locales/en/aiAssistant.ts')
for (const key of ['outsideChangesBanner', 'outsideChangesConfirm', 'outsideChangesUnlocated']) {
  yes(
    new RegExp(`\\b${key}\\s*:`).test(zh) && new RegExp(`\\b${key}\\s*:`).test(en),
    `i18n ${key}（zh+en）`,
  )
}

// ---- 7. 动态 import 后复检 hostRef（卸载竞态） ----
// onMounted 里连续 await 动态 import；期间组件被 v-if 掉时模板 ref 已置空，
// 再 monaco.editor.create(null) 会抛 `parentNode` 异常（2026-11-17 实测）。
// 入口那次 if (!hostRef.value) 在 await 之前，兜不住这里。
yes(
  /if \(!hostRef\.value\) return\s*\n\s*editor = monaco\.editor\.create\(hostRef\.value/.test(editor),
  '★monaco create 之前复检 hostRef（异步 import 期间组件可能已卸载）',
)

console.log(`\n${passed + failed} 条断言：${passed} 通过 / ${failed} 失败`)
console.log(failed === 0 ? 'ALL PASS' : `${failed} FAILED`)
process.exit(failed === 0 ? 0 : 1)
