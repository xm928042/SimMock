/**
 * Task 10 守卫：Dock 页面 chip、补充示例浮层接线与请求级字段负向证据。
 *
 * 覆盖面（R19/F7 + R38 + R45/R47）：
 *   1. chip 显示页面桥 activePage().label，无 provider 时隐藏；
 *   2. /v2/plan 的 page_state 经 pageStateRecord 收窄（负向：禁止直传 PageState）；
 *   3. 只有 generate_template / generate_sql 打开浮层，且在 dropLocal 之前拦截；
 *   4. store.send 第二参固定 selectedModelId.value，opts 带 generationHint；
 *   5. pendingHint 生命周期全部经 nextPendingHint（submit/send-failed/send-success/cancel）；
 *   6. 真跑 buildAssistantStreamBody：page_state / generation_hint 只在顶层，
 *      context / meta 不含其值；真跑 pageStateRecord（null + 浅拷贝）；
 *   7. store / AIMessage / 本地气泡 / 会话历史不携带请求级字段，不写日志与浏览器存储。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-assistant-page-chip.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import ts from 'typescript'
import { pageStateRecord } from '../src/utils/generationHint.ts'
import { buildAssistantStreamContext } from '../src/utils/assistantStreamContext.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

/** 去掉块注释 / HTML 注释，避免把注释里的示例当成真实实现（假绿）。 */
const stripComments = (src: string) => src
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .split('\n')
  .filter((line) => !/^\s*(\*|\/\/|--)/.test(line))
  .join('\n')
/** 只看代码行：注释里出现组件名/字段名是说明文字，不是实现。 */
const codeOnly = (src: string) => src
  .split('\n')
  .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
  .join('\n')

const dockRaw = read('src/components/assistant/AiAssistantDock.vue')
const dock = codeOnly(stripComments(dockRaw))
/**
 * 解析 <script setup> 的 AST：注释是 trivia，不参与属性/展开判断，
 * 避免「删掉真实展开、只在行尾留 // ...requestOpts,」仍然命中。
 */
const dockScript = dockRaw.match(/<script setup[^>]*>([\s\S]*?)<\/script>/)?.[1] ?? ''
const dockSf = ts.createSourceFile(
  'AiAssistantDock.ts', dockScript, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TS,
)
/** 收集 `object.method(...)` 调用（只用于读本仓源码，不做通用解析）。 */
function callsOf(sf: ts.SourceFile, object: string, method: string): ts.CallExpression[] {
  const out: ts.CallExpression[] = []
  const visit = (node: ts.Node): void => {
    if (ts.isCallExpression(node)
      && ts.isPropertyAccessExpression(node.expression)
      && ts.isIdentifier(node.expression.expression)
      && node.expression.expression.text === object
      && node.expression.name.text === method) out.push(node)
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return out
}
/** 0 步首次发送：store.send(text, selectedModelId.value, opts) 恰一处。 */
const submitSendCalls = callsOf(dockSf, 'store', 'send').filter((call) => {
  if (!(call.arguments.length === 3
    && call.arguments[0].getText(dockSf) === 'text'
    && call.arguments[1].getText(dockSf).replace(/\s+/g, '') === 'selectedModelId.value'
  )) return false
  // P1-2 后导航分支也带第三参（{ turnContext }），这里只收「0 步首次发送」：
  // 第三参必须是对象字面量且真实展开 ...requestOpts（请求级字段的唯一入口）。
  const opts = call.arguments[2]
  return ts.isObjectLiteralExpression(opts) && opts.properties.some((prop) =>
    ts.isSpreadAssignment(prop)
    && prop.expression.getText(dockSf).replace(/\s+/g, '') === 'requestOpts')
})
const store = codeOnly(stripComments(read('src/stores/assistant.ts')))
const api = read('src/api/aiAssistant.ts')
const util = codeOnly(stripComments(read('src/utils/generationHint.ts')))
const dialogRaw = read('src/components/assistant/GenerationHintDialog.vue')
const dialog = codeOnly(stripComments(dialogRaw))

let pass = 0
let fails = 0
function check(label: string, fn: () => void): void {
  try {
    fn()
    pass += 1
    console.log(`✓ ${label}`)
  } catch (err) {
    fails += 1
    console.error(`✗ ${label}: ${(err as Error).message.split('\n')[0]}`)
  }
}

/** submit 函数体（与 ai-assistant-dock.test.mts 同锚点，避免正则提前截断）。 */
const submitBody = dock.match(/async function submit\(\)\s*\{[\s\S]*?\n\}\n\n\/\/ 下拉数据的请求序号/)?.[0]
  ?? dock.match(/async function submit\(\)[\s\S]*?\n\}/)?.[0] ?? ''
const taskIdx = submitBody.indexOf('if (result.task != null)')
const elseIdx = taskIdx >= 0 ? submitBody.indexOf('} else {', taskIdx) : -1
const elseBlock = elseIdx >= 0 ? submitBody.slice(elseIdx, submitBody.indexOf('} catch {')) : ''

console.log('\n== 1) 页面 chip（activePage().label，无 provider 隐藏）==')
check('1.1 dock 引入 page bridge store 并实例化', () => {
  assert.match(dock, /import \{ useAssistantPageBridgeStore \} from '@\/stores\/assistantPageBridge'/)
  assert.match(dock, /const bridge = useAssistantPageBridgeStore\(\)/)
})
check('1.2 chip 值是 activePage() 的实时计算属性', () => {
  assert.match(dock, /const activePage = computed\(\(\) => bridge\.activePage\(\)\)/)
  assert.match(dockRaw, /v-if="activePage"/)
  assert.match(dockRaw, /activePage\.label/)
})
check('1.3 chip 挂在上下文托盘行内（ai-context-tray 内、添加按钮之前）', () => {
  const tray = dockRaw.indexOf('class="ai-context-tray"')
  const chip = dockRaw.indexOf('class="ai-page-chip"')
  const add = dockRaw.indexOf('class="ai-context-add"')
  assert.ok(tray >= 0, '找到 ai-context-tray')
  assert.ok(chip > tray, 'chip 在托盘内')
  assert.ok(add > chip, 'chip 在添加按钮之前')
})
check('1.4 无 provider 时隐藏（v-if 绑 activePage 实体）', () => {
  assert.match(dockRaw, /<div v-if="activePage" class="ai-page-chip"/)
})

console.log('\n== 2) /v2/plan page_state：pageStateRecord 收窄 ==')
const planCall = dock.match(/planV2Task\(\{[\s\S]*?\n\s*\}\)/)?.[0] ?? ''
check('2.1 planV2Task 的 page_state 经 pageStateRecord 转换', () => {
  assert.ok(planCall.length > 0, '能切出 planV2Task 调用')
  assert.match(planCall, /page_state:\s*pageStateRecord\(bridge\.currentState\(\)\)/)
})
check('2.2 负向：不得把 PageState 直传（TS2322 形态）', () => {
  assert.ok(!/page_state:\s*bridge\.currentState\(\)/.test(dock), '禁止 page_state: bridge.currentState() 直传')
})

console.log('\n== 3) 生成预路由：浮层时机与能力门 ==')
check('3.1 只有 generate_template / generate_sql 打开浮层', () => {
  assert.ok(elseBlock.length > 0, '能切出 task==null 的 else 分支')
  assert.match(elseBlock, /capability === 'generate_template' \|\| capability === 'generate_sql'/)
  assert.ok(!/generate_pre_steps/.test(dock), 'generate_pre_steps 不得出现在 dock')
})
check('3.2 浮层在 dropLocal() 之前拦截，提交后才发 /stream', () => {
  const gate = elseBlock.indexOf("capability === 'generate_template'")
  const open = elseBlock.indexOf('requestGenerationHint(', gate)
  const drop = elseBlock.indexOf('dropLocal()', gate)
  const send = elseBlock.indexOf('store.send(text', gate)
  assert.ok(gate >= 0, '能力门存在')
  assert.ok(open > gate, '门内打开浮层')
  assert.ok(drop > open, '浮层提交后才 dropLocal')
  assert.ok(send > drop, 'dropLocal 之后才 send')
})
check('3.3 等待浮层期间 planSeq 失效必须作废（不发送、不回填新会话）', () => {
  const afterOpen = elseBlock.slice(elseBlock.indexOf('requestGenerationHint('))
  assert.match(afterOpen, /if \(seq !== planSeq\)[\s\S]{0,160}return/)
})

console.log('\n== 4) store.send 接线（第二参与 generationHint）==')
const sendCall = elseBlock.match(/store\.send\(text[\s\S]*?\n\s*\}\)/)?.[0] ?? ''
const requestOpts = elseBlock.match(/const requestOpts = \{[\s\S]*?\n\s*\}/)?.[0] ?? ''
check('4.1 第二参是真实变量 selectedModelId.value', () => {
  assert.ok(sendCall.length > 0, '能切出 store.send 调用')
  assert.match(sendCall, /store\.send\(text,\s*selectedModelId\.value,\s*\{/)
})
check('4.2 负向：不得使用不存在的 model 变量（TS2304 形态）', () => {
  assert.ok(!/store\.send\(text,\s*model\s*,/.test(dock), '禁止 store.send(text, model, ...)')
})
check('4.3 发送 opts 的请求级字段只经 requestOpts 展开（AST 判定）', () => {
  assert.match(requestOpts, /generationHint/)
  assert.match(requestOpts, /pageState:\s*pageStateRecord\(bridge\.currentState\(\)\)/)
  // 只看真实 AST 节点：行尾注释 // ...requestOpts, 不会伪造出展开属性。
  assert.equal(submitSendCalls.length, 1,
    '0 步首次发送必须恰有一处 store.send(text, selectedModelId.value, opts)')
  const sendOpts = submitSendCalls[0]!.arguments[2]
  assert.ok(ts.isObjectLiteralExpression(sendOpts), 'store.send 第三参必须是对象字面量')
  const spreads = sendOpts.properties
    .filter(ts.isSpreadAssignment)
    .map((p) => p.expression.getText(dockSf).replace(/\s+/g, ''))
  assert.ok(spreads.includes('requestOpts'), '请求级字段必须真实展开 ...requestOpts（注释不算）')
  const directRequestKeys = sendOpts.properties
    .filter((p) => !ts.isSpreadAssignment(p))
    .map((p) => p.getText(dockSf))
    .filter((text) => /^(pageState|generationHint)\b/.test(text))
  // spread 绕过（final review M10）：`...{ pageState: null }` 不是直接属性，
  // 但同样把请求级字段混进 opts。检查所有 spread 实参：若它本身是对象字面量
  // 且直接含 pageState / generationHint 键，判红。`...requestOpts`（标识符）
  // 与图片相关的条件展开（imageIds / images）形状不同，不受影响。
  const unwrapExpr = (expr: ts.Expression): ts.Expression => {
    let cur = expr
    while (
      ts.isParenthesizedExpression(cur)
      || ts.isAsExpression(cur)
      || ts.isTypeAssertionExpression(cur)
      || ts.isSatisfiesExpression(cur)
    ) cur = cur.expression
    return cur
  }
  const spreadRequestKeys: string[] = []
  for (const prop of sendOpts.properties) {
    if (!ts.isSpreadAssignment(prop)) continue
    const spreadArg = unwrapExpr(prop.expression)
    if (!ts.isObjectLiteralExpression(spreadArg)) continue
    for (const inner of spreadArg.properties) {
      if (ts.isSpreadAssignment(inner)) continue
      const text = inner.getText(dockSf)
      if (/^(pageState|generationHint)\b/.test(text)) spreadRequestKeys.push(text)
    }
  }
  assert.deepEqual(
    [...directRequestKeys, ...spreadRequestKeys], [],
    `send opts 不得直接或经对象 spread 写 pageState / generationHint：${[...directRequestKeys, ...spreadRequestKeys].join('; ')}`,
  )
})
check('4.4 直接生成 / 关闭 / ESC / 空文本不传 hint（空串不进入 opts）', () => {
  assert.match(requestOpts, /\.\.\.\(generationHint \? \{ generationHint \} : \{\}\)/)
  assert.ok(!/generationHint:\s*''/.test(dock))
})
check('4.5 dock 挂载 GenerationHintDialog 并接线 visible / capability / submit', () => {
  assert.match(dock, /import GenerationHintDialog from '@\/components\/assistant\/GenerationHintDialog\.vue'/)
  assert.match(dockRaw, /<GenerationHintDialog\b/)
  assert.match(dockRaw, /v-model:visible="hintDialogVisible"/)
  assert.match(dockRaw, /:capability="hintCapability"/)
  assert.match(dockRaw, /@submit="onGenerationHintSubmit"/)
  assert.match(dock, /import \{ nextPendingHint, pageStateRecord \} from '@\/utils\/generationHint'/)
})

console.log('\n== 5) pendingHint 生命周期（R19/F7）==')
check('5.1 pendingHint 是组件内存 ref（刷新即丢，不进 store/存储）', () => {
  assert.match(dock, /const pendingHint = ref\(''\)/)
  for (const [name, src] of [['dock', dock], ['util', util], ['dialog', dialog]] as const) {
    assert.ok(!/localStorage|sessionStorage|indexedDB/.test(src), `${name} 不得写浏览器存储`)
  }
})
check('5.2 提交 / 失败 / 成功 / 取消全部经 nextPendingHint', () => {
  assert.match(dock, /nextPendingHint\(hint,\s*'submit'\)/)
  assert.match(dock, /nextPendingHint\(pendingHint\.value,\s*'send-failed'\)/)
  assert.match(dock, /nextPendingHint\('',\s*'send-success'\)/)
  assert.match(dock, /nextPendingHint\('',\s*'cancel'\)/)
})
check('5.3 发送失败保留 hint，成功才清空（与 store.send 返回值同点）', () => {
  const okIdx = elseBlock.indexOf('if (ok)')
  const successIdx = elseBlock.indexOf("nextPendingHint('', 'send-success')", okIdx)
  const failIdx = elseBlock.indexOf("nextPendingHint(pendingHint.value, 'send-failed')", okIdx)
  assert.ok(okIdx >= 0 && successIdx > okIdx && failIdx > okIdx)
})

console.log('\n== 6) 浮层组件契约 ==')
check('6.1 props / emits 形状', () => {
  assert.match(dialog, /visible:\s*boolean/)
  assert.match(dialog, /capability:\s*'generate_template'\s*\|\s*'generate_sql'/)
  assert.match(dialog, /maxChars\?:\s*number/)
  assert.match(dialog, /\(e: 'update:visible', v: boolean\)/)
  assert.match(dialog, /\(e: 'submit', hint: string\)/)
})
check('6.2 模板分段 + SQL 单框 + 两个按钮', () => {
  assert.match(dialog, /generationHintRequest/)
  assert.match(dialog, /generationHintExpected/)
  assert.match(dialog, /generationHintSql/)
  assert.match(dialog, /generationHintDirect/)
  assert.match(dialog, /generationHintWith/)
  assert.match(dialog, /:disabled="!text\.trim\(\)"/)
  assert.match(dialog, /type="primary"/)
})
check('6.3 直接生成默认焦点（Enter 可触发）', () => {
  assert.match(dialog, /directButtonRef/)
  assert.match(dialog, /@opened="focusDirect"/)
  assert.match(dialog, /\.focus\?\.\(\)|focus\(\)/)
})
check('6.4 关闭 / ESC / 遮罩：未提交时 submit(空串)', () => {
  assert.match(dialog, /@close="onDialogClose"/)
  assert.match(dialog, /if \(submitted\.value\) return/)
  assert.match(dialog, /emit\('submit', ''\)/)
})
check('6.5 提交值经 buildGenerationHint（4000 截断与标签唯一真源）', () => {
  assert.match(dialog, /buildGenerationHint\(props\.capability/)
  assert.match(dialog, /GENERATION_HINT_MAX_CHARS/)
})
check('6.6 计数器与超限提示；空文本提示走 i18n', () => {
  assert.match(dialog, /generationHintCount/)
  assert.match(dialog, /generationHintEmpty/)
})
check('6.7 组件零中文硬编码（全部走 i18n）', () => {
  assert.ok(!/[㐀-䶿一-鿿豈-﫿]/.test(dialog), 'GenerationHintDialog 不得含中文字面量/文本节点')
})

console.log('\n== 7) 真跑 buildAssistantStreamBody：请求级字段只在顶层 ==')
check('7.1 page_state / generation_hint 顶层且 context / meta 不含其值', () => {
  const fn = api.match(/export function buildAssistantStreamBody\([\s\S]*?\n\}/)?.[0] ?? ''
  assert.ok(fn.length > 0, '必须能抽出可独立真跑的纯函数')
  const js = ts.transpileModule(fn, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const sandbox = { exports: {} as Record<string, unknown> }
  vm.runInNewContext(js, sandbox)
  const build = sandbox.exports.buildAssistantStreamBody as
    ((p: Record<string, unknown>, l: string) => Record<string, unknown>) | undefined
  assert.equal(typeof build, 'function')
  const PAGE = { kind: 'bank_op', project_id: 7, current_sql: 'PAGE_STATE_SENTINEL' }
  const HINT = 'GENERATION_HINT_SENTINEL'
  const body = build!({
    conversation_id: 1,
    message: 'hi',
    context: { route: '/projects/7/workbench' },
    page_state: PAGE,
    generation_hint: HINT,
  }, 'zh-CN')
  assert.deepEqual(body.page_state, PAGE)
  assert.equal(body.generation_hint, HINT)
  const serialized = JSON.stringify(body)
  assert.equal(serialized.match(/PAGE_STATE_SENTINEL/g)?.length, 1, 'page_state 只出现一次（顶层）')
  assert.equal(serialized.match(/GENERATION_HINT_SENTINEL/g)?.length, 1, 'generation_hint 只出现一次（顶层）')
  const nested = JSON.stringify({ context: body.context, meta: body.meta ?? null })
  assert.ok(!nested.includes('PAGE_STATE_SENTINEL') && !nested.includes('GENERATION_HINT_SENTINEL'),
    'context / meta 递归序列化后不得含请求级字段值')
})

console.log('\n== 8) store 透传与负向证据（不落库 / 日志 / meta / 历史）==')
check('8.1 send opts 增加 pageState / generationHint', () => {
  assert.match(store, /pageState\?:\s*Record<string,\s*unknown>\s*\|\s*null/)
  assert.match(store, /generationHint\?:\s*string/)
})
check('8.2 /stream 载荷顶层透传（R45 精确形态）', () => {
  assert.match(store, /\.\.\.\(opts\?\.pageState !== undefined \? \{ page_state: opts\.pageState \} : \{\}\)/)
  assert.match(store, /\.\.\.\(opts\?\.generationHint !== undefined\s*\?\s*\{ generation_hint: opts\.generationHint \}\s*:\s*\{\}\)/)
  assert.equal((store.match(/page_state/g) ?? []).length, 1, 'page_state 只出现在 /stream 载荷')
  assert.equal((store.match(/generation_hint/g) ?? []).length, 1, 'generation_hint 只出现在 /stream 载荷')
})
check('8.3 AIMessage / 本地气泡 / ChatItem 不携带请求级字段', () => {
  const chatItem = store.match(/export interface ChatItem \{[\s\S]*?\n\}/)?.[0] ?? ''
  assert.ok(chatItem.length > 0, '能切出 ChatItem')
  assert.ok(!/pageState|generationHint|page_state|generation_hint/.test(chatItem), 'ChatItem 不得带请求级字段')
  const firstPush = store.match(/messages\.value\.push\(\{[\s\S]*?\n\s*\}\)/)?.[0] ?? ''
  assert.ok(firstPush.length > 0, '能切出用户消息 push')
  assert.ok(!/pageState|generationHint|page_state|generation_hint/.test(firstPush), '用户气泡不得带请求级字段')
  const reply = store.match(/const reply = reactive<ChatItem>\(\{[\s\S]*?\n\s*\}\)/)?.[0] ?? ''
  assert.ok(reply.length > 0, '能切出 assistant 气泡')
  assert.ok(!/pageState|generationHint|page_state|generation_hint/.test(reply), 'assistant 气泡不得带请求级字段')
})
check('8.4 不写日志 / 浏览器存储，不进会话历史参数', () => {
  assert.ok(!/console\.(log|info|debug|warn|error)/.test(store), 'store 不得写日志')
  assert.ok(!/localStorage\.setItem|sessionStorage\.setItem|indexedDB\./.test(store), 'store 不得写浏览器存储')
  assert.ok(!/ensureConversation\([^)]*(pageState|generationHint)/.test(store), '建会话不得带请求级字段')
  assert.ok(!/refreshConversations\([^)]*(pageState|generationHint)/.test(store), '历史刷新不得带请求级字段')
})
check('8.5 hint 的唯一出口是 store.send opts（可证伪的行级白名单）', () => {
  const hintLines = dock.split('\n')
    .map((line) => line.trim())
    .filter((line) => line.includes('generationHint') && !line.includes("from '@/utils/generationHint'"))
  assert.equal(hintLines.length, 5, `generationHint 代码行数应为 5（新增出口必须显式审查）：\n${hintLines.join('\n')}`)
  const allowed = [
    /^let generationHint: string \| undefined$/,
    /^generationHint = retainedHint$/,
    /^generationHint = hint$/,
    /^if \(generationHint === undefined && pendingHint\.value\) \{$/,
    /^\.\.\.\(generationHint \? \{ generationHint \} : \{\}\),$/,
  ]
  for (const line of hintLines) {
    assert.ok(allowed.some((re) => re.test(line)), `未授权的 generationHint 使用：${line}`)
  }
  assert.equal((dock.match(/\{ generationHint \}/g) ?? []).length, 1, '只允许 send opts 中的 shorthand 出口')
  assert.match(requestOpts, /\.\.\.\(generationHint \? \{ generationHint \} : \{\}\)/)
  assert.ok(!/[{,]\s*generationHint\s*:/.test(dock), '禁止把 hint 作为对象属性写入其它载荷')
})
check('8.6 hint 与试运行 / apply / context / plan 同行即红（目标性负向）', () => {
  assert.ok(!/(current_body|current_sql|body:|sql:|sample_vars|updateContext|applySqlCard|applyTemplateCard|planV2Task)[^\n]{0,160}generationHint/.test(dock),
    'hint 不得进入正文 / SQL / 试运行 / apply / context / plan')
  assert.ok(!/updateContext\([^)]*pageStateRecord/.test(dock), 'page_state 不得写进 context')
})

console.log('\n== 9) pageStateRecord 真跑：null 与浅拷贝 ==')
check('9.1 null 保持 null；非空返回拷贝而非引用', () => {
  assert.equal(pageStateRecord(null), null)
  const state = { kind: 'bank_op', project_id: 7 }
  const record = pageStateRecord(state as never)
  assert.notEqual(record, state, '不得直传 PageState 引用')
  assert.deepEqual(record, state)
})

console.log('\n== 10) i18n：chip 与浮层键中英同步 ==')
check('10.1 12 个键在 zh/en 都存在', () => {
  const zh = read('src/locales/zh-CN/aiAssistant.ts')
  const en = read('src/locales/en/aiAssistant.ts')
  const keys = [
    'pageTemplateChip', 'pageBankOpChip', 'pageNewOp', 'pageReadonly',
    'generationHintTitle', 'generationHintRequest', 'generationHintExpected',
    'generationHintSql', 'generationHintDirect', 'generationHintWith',
    'generationHintCount', 'generationHintEmpty',
  ]
  for (const key of keys) {
    assert.match(zh, new RegExp(`\\b${key}:`), `zh 缺 ${key}`)
    assert.match(en, new RegExp(`\\b${key}:`), `en 缺 ${key}`)
  }
})
check('10.2 chip 文案与设计 §3.2 逐字一致（名称空/只读由 provider 拼）', () => {
  const zh = read('src/locales/zh-CN/aiAssistant.ts')
  assert.match(zh, /pageTemplateChip:\s*'当前响应模板：\{method\} \{path\} · \{name\}'/)
  assert.match(zh, /pageBankOpChip:\s*'当前 SQL 操作：\{name\}'/)
  assert.match(zh, /pageNewOp:\s*'新建操作'/)
  assert.match(zh, /pageReadonly:\s*'只读'/)
})

console.log('\n== 11) F2：context 组装真跑（请求级字段绝不进入 context）==')
check('11.1 store.send 复用唯一 context 组装纯函数，且组装块不自行拼 base', () => {
  const ctxBlock = store.match(/context:\s*\(\(\)\s*=>\s*\{[\s\S]*?\n\s*\}\)\(\),/)?.[0] ?? ''
  assert.ok(ctxBlock.length > 0, '能切出 send 的 context 组装块')
  assert.match(ctxBlock, /buildAssistantStreamContext\(/)
  assert.ok(!/return base|\.\.\.base|pageState|generationHint|page_state|generation_hint/.test(ctxBlock),
    'context 组装块不得自行返回 base 或读取请求级字段')
})
check('11.2 真跑：无 base / 无选区返回最小 context，请求级哨兵不出现', () => {
  const out = buildAssistantStreamContext(null, null, {
    pageState: { kind: 'bank_op', current_sql: 'PAGE_SENTINEL' },
    generationHint: 'HINT_SENTINEL',
  })
  assert.deepEqual(out, { route: '', items: [] })
  const json = JSON.stringify(out)
  assert.ok(!json.includes('PAGE_SENTINEL'), 'page_state 不得进入 context')
  assert.ok(!json.includes('HINT_SENTINEL'), 'generation_hint 不得进入 context')
})
check('11.3 真跑：选区命中并入且不污染 base、不带请求级字段', () => {
  const base = { route: '/p/1', items: [{ client_id: 'c1' }] }
  const selection = { client_id: 'c1', field: 'response_template' as const, start: 1, end: 2, text: 'x' }
  const out = buildAssistantStreamContext(base, selection, {
    pageState: { kind: 'x' },
    generationHint: 'HINT_SENTINEL',
  })
  assert.deepEqual(out.selection, selection)
  assert.notEqual(out, base, '命中选区必须返回浅拷贝')
  assert.deepEqual(base, { route: '/p/1', items: [{ client_id: 'c1' }] }, '不得污染 store 的 context')
  assert.ok(!JSON.stringify(out).includes('HINT_SENTINEL'))
})
check('11.4 真跑：选区不在托盘 → 提示一次且不并入', () => {
  const base = { route: '/p/1', items: [{ client_id: 'c1' }] }
  const selection = { client_id: 'cX', field: 'response_template' as const, start: 1, end: 2, text: 'x' }
  let notified = 0
  const out = buildAssistantStreamContext(base, selection, {
    pageState: { kind: 'x' },
    generationHint: 'HINT_SENTINEL',
  }, () => { notified += 1 })
  assert.equal(notified, 1)
  assert.equal(out.selection, undefined)
  assert.deepEqual(out, base)
  assert.ok(!JSON.stringify(out).includes('HINT_SENTINEL'))
})

console.log('\n== 12) F1：补充示例浮层层级必须高于 dock 与 dock popper ==')
check('12.1 源码提取 z-index：dialog > dock 且 dialog > popper', () => {
  const pick = (src: string, re: RegExp, label: string): number => {
    const m = src.match(re)
    assert.ok(m, `缺少 ${label} 的 z-index`)
    assert.match(m[1], /^\d+$/, `${label} 的 z-index 不是纯数字：${JSON.stringify(m[1])}`)
    const n = Number(m[1])
    assert.ok(Number.isFinite(n), `${label} 的 z-index 无法解析`)
    return n
  }
  const dockZ = pick(dock, /\.ai-dock\s*\{[^}]*?\bz-index\s*:\s*(\d+)\s*;/, 'dock')
  const popperZ = pick(dock, /:global\(\.ai-dock-popper\)\s*\{[^}]*?\bz-index\s*:\s*(\d+)\s*(?:!important)?\s*;/, 'dock popper')
  const dialogZ = pick(dialog, /:z-index="\s*(\d+)\s*"/, 'GenerationHintDialog')
  assert.ok(dockZ >= 3000, `dock z-index 异常：${dockZ}`)
  assert.ok(dialogZ > dockZ, `dialog(${dialogZ}) 必须高于 dock(${dockZ})`)
  assert.ok(dialogZ > popperZ, `dialog(${dialogZ}) 必须高于 dock popper(${popperZ})`)
})
check('12.2 负向：dialog 不得缺省或使用 auto/inherit，且只能有一个显式 z-index', () => {
  assert.ok(!/:z-index="(auto|inherit|unset)"/.test(dialog))
  assert.equal((dialog.match(/:z-index="/g) ?? []).length, 1, 'dialog 只应有一个显式 z-index')
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
