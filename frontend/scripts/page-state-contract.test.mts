/**
 * 跨端 page_state 键集合契约守卫（统一入口 Task 6；fix round 2 S2/S4）。
 *
 * 后端 page_state.py 的两个 Pydantic 模型是解析侧真源；前端 PageState 是
 * 发送侧真源。两端必须覆盖同一组键。S2 后：后端键必须**声明在两个模型的
 * 类体内**（按 `^\s{4}key\s*:` 切类体扫描），文件里注释/辅助函数出现键名
 * 不算数 —— 那正是「删字段 + 注释补词」变异的假绿面。
 *
 * S4 后：请求级字段（page_state / generation_hint）在 /stream 请求体里只能
 * 是顶层键；请求体的 `context` / `meta` 递归序列化后不得携带其值；
 * `streamAssistant` 之外不得新增写端点或落库调用。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/page-state-contract.test.mts
 */
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import ts from 'typescript'

const root = fileURLToPath(new URL('..', import.meta.url))
const bePath = `${root}../backend/app/services/ai_assistant/page_state.py`
const fePath = `${root}src/stores/assistantPageBridge.ts`

let pass = 0
let fails = 0
function check(label: string, fn: () => void) {
  try { fn(); pass++; console.log(`✓ ${label}`) }
  catch (e) { fails++; console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`) }
}

check('0.1 后端 page_state.py 存在', () => assert.ok(existsSync(bePath)))
check('0.2 前端 assistantPageBridge.ts 存在', () => assert.ok(existsSync(fePath)))

const be = readFileSync(bePath, 'utf8')
const fe = readFileSync(fePath, 'utf8')
const match = readFileSync(`${root}src/utils/assistantPageMatch.ts`, 'utf8')
const streamApi = readFileSync(`${root}src/api/aiAssistant.ts`, 'utf8')
const planApi = readFileSync(`${root}src/api/aiAssistantV2.ts`, 'utf8')

// 前端 PageState 接口体 + 它继承的 PageIdentity：键集合是两处之和。
const feBodyRaw = fe.match(/export interface PageState[\s\S]*?\n\}/)?.[0] ?? ''
const identityBody = match.match(/export interface PageIdentity \{[\s\S]*?\n\}/)?.[0] ?? ''
const feBody = `${feBodyRaw}\n${identityBody}`
// 后端：两个模型 + page_state_hints 的声明区，按键名逐条正则查（允许 ? 与类型标注）。
const KEYS = [
  'kind', 'project_id', 'api_id', 'example_id', 'operation_id',
  'datasource_id', 'response_format', 'current_body', 'selection',
  'sample_vars', 'name', 'current_sql', 'readonly', 'page_token',
]

check('0.3 前端能切出 PageState / PageIdentity 两个接口体', () => {
  assert.ok(feBodyRaw.length > 0)
  assert.ok(identityBody.length > 0)
  assert.match(feBodyRaw, /extends PageIdentity/, '键集合必须按继承链展开')
})
check('0.4 后端能切出两个 page_state 模型', () => {
  assert.match(be, /class ExampleEditorPageState/)
  assert.match(be, /class BankOpPageState/)
  assert.match(be, /def page_state_hints/)
})
// S2：用 TypeScript AST 无关的精确类体切法 —— Python 类体是 `class X(...):`
// 到下一个顶层（`class`/`def` 或 EOF）之间的缩进块；只认 `^\s{4}key:` 字段声明。
// 注释里的 `    key:` 会被 ^ 与冒号后的类型/赋值正则挡住（注释以 # 开头）。
function pyClassBody(name: string): string {
  const re = new RegExp(`^class ${name}\\b[^\\n]*:\\n([\\s\\S]*?)(?=^class |^def |\\Z)`, 'm')
  return be.match(re)?.[1] ?? ''
}
const exampleBody = pyClassBody('ExampleEditorPageState')
const bankBody = pyClassBody('BankOpPageState')
const modelBodies = `${exampleBody}\n${bankBody}`
check('0.5 S2 能按两个 Pydantic 模型声明体切出字段（非全文关键词）', () => {
  assert.ok(exampleBody.length > 0, '切出 ExampleEditorPageState 类体')
  assert.ok(bankBody.length > 0, '切出 BankOpPageState 类体')
  assert.match(exampleBody, /^\s{4}kind\s*:/m)
  assert.match(bankBody, /^\s{4}current_sql\s*:/m)
  // 辅助函数里的键名不得进入并集：_truncate_example 也含 current_body。
  assert.ok(!modelBodies.includes('def _truncate_example'), '模型体切片不得含辅助函数')
})

for (const key of KEYS) {
  check(`1.${key} 前端 PageState 声明了 ${key}（允许 ?）`, () => {
    assert.ok(new RegExp(`\\b${key}\\??\\s*:`).test(feBody), `PageState 缺少 ${key}`)
  })
  check(`2.${key} 后端 Pydantic 模型类体声明了 ${key}（S2，不是全文出现）`, () => {
    // 只在两个模型的字段声明行里找；删字段后即便注释/辅助函数补词也红。
    assert.ok(new RegExp(`^\\s{4}${key}\\s*:`, 'm').test(modelBodies),
      `后端两个模型的声明体缺少字段 ${key}（辅助函数/注释不算）`)
  })
}

// 三个交叉约束：单靠「出现过键名」抓不到，必须落在具体结构里。
check('3.1 前端 PageKind 是两种 kind（声明在匹配纯函数里，bridge 再导出）', () => {
  assert.match(match, /type PageKind = 'example_editor' \| 'bank_op'/)
  assert.match(feBodyRaw, /kind:\s*PageKind/)
  assert.match(fe, /export type \{ PageKind, PageIdentity \}/)
})
check('3.2 后端两模型按 Literal 收敛 kind', () => {
  assert.match(be, /kind: Literal\["example_editor"\]/)
  assert.match(be, /kind: Literal\["bank_op"\]/)
})
check('3.3 前端 page_token 是必填 string（与后端默认空串对齐）', () =>
  assert.match(feBody, /page_token:\s*string(?!\s*\|)/))
check('3.4 前端 project_id 是必填 number（与后端 int 对齐）', () =>
  assert.match(feBody, /project_id:\s*number(?!\s*\|)/))
check('3.5 getCaptureVars / focusCaptureArea 不进入 page_state', () => {
  // 这两个是前端补充，只出现在 PageProvider 里；PageState 接口体不得包含。
  assert.ok(!/getCaptureVars|focusCaptureArea/.test(feBody))
  assert.match(fe, /getCaptureVars\?:/)
  assert.match(fe, /focusCaptureArea\?:/)
})
check('3.6 后端 page_state_hints 不带正文/选区/变量内容', () => {
  const hints = be.match(/def page_state_hints\([\s\S]*?\n(?=\ndef |\nclass |\Z)/)?.[0] ?? ''
  assert.ok(hints.length > 0)
  assert.ok(!/current_body|current_sql|sample_vars|"selection"/.test(hints))
})
check('3.7 S4 请求级字段不落库（AST，禁写允许 401 清 token）', () => {
  // 旧判据是全文 !/localStorage|sessionStorage/：只要换个拼接形态就绕过；
  // 改为 AST 只看「写入」调用面，removeItem 是 401 分支清 token，不算落库。
  const sf = ts.createSourceFile('aiAssistant.ts', streamApi, ts.ScriptTarget.ES2022, true)
  const banned: string[] = []
  const visit = (node: ts.Node): void => {
    if (ts.isCallExpression(node)) {
      const expr = node.expression.getText(sf).replace(/\s+/g, '')
      if (/^(localStorage|sessionStorage)\.setItem$/.test(expr)) banned.push(expr)
      if (/^indexedDB\./.test(expr)) banned.push(expr)
    }
    if (ts.isBinaryExpression(node)
      && node.operatorToken.kind === ts.SyntaxKind.EqualsToken
      && node.left.getText(sf).replace(/\s+/g, '') === 'document.cookie') {
      banned.push('document.cookie=')
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  assert.deepEqual(banned, [], `请求级数据不得写浏览器存储：${banned.join('; ')}`)
})

// ---- 4) API 类型接线（Task 4/5 卡片字段 + /stream + /v2/plan）----
const streamBody = streamApi.match(/export interface AssistantStreamPayload[\s\S]*?\n\}/)?.[0] ?? ''
const cardBody = streamApi.match(/export interface ActionCardState[\s\S]*?\n\}/)?.[0] ?? ''
const planFn = planApi.slice(
  planApi.indexOf('export async function planV2Task('),
  planApi.indexOf('return (await api.post(', planApi.indexOf('export async function planV2Task(')),
)
const planArgs = planFn

check('4.1 /stream 载荷类型带 page_state / generation_hint', () => {
  assert.match(streamBody, /page_state\?:\s*Record<string, unknown> \| null/)
  assert.match(streamBody, /generation_hint\?:\s*string/)
})
check('4.2 S4 streamAssistant 请求体：请求级字段仅顶层、context/meta 不含值', () => {
  assert.match(streamApi, /page_state:\s*payload\.page_state/)
  assert.match(streamApi, /generation_hint:\s*payload\.generation_hint/)
  // 注释里提到 AIMessage.context 不算；这里只看**构造结果**（下面真跑纯函数）。
  // 原源码正则会误伤注释文本，故由行为级断言取代。
  // 真跑构造结果：抽出纯函数并 transpile 到 VM 里执行（不加载 @/api/client）。
  const fn = streamApi.match(/export function buildAssistantStreamBody\([\s\S]*?\n\}/)?.[0] ?? ''
  assert.ok(fn.length > 0, '必须抽出可独立真跑的 buildAssistantStreamBody 纯函数')
  const js = ts.transpileModule(fn, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const sandbox = { exports: {} as Record<string, unknown> }
  vm.runInNewContext(js, sandbox)
  const build = sandbox.exports.buildAssistantStreamBody as
    ((p: Record<string, unknown>, l: string) => Record<string, unknown>) | undefined
  assert.equal(typeof build, 'function')
  const PAGE = { kind: 'bank_op', project_id: 7, current_sql: 'REQUEST_SENTINEL_SQL' }
  const HINT = 'REQUEST_SENTINEL_HINT'
  const body = build!({
    conversation_id: 1, message: 'hi',
    context: { route: '/projects/7/workbench' },
    page_state: PAGE,
    generation_hint: HINT,
  }, 'zh-CN')
  // 顶层键：两个请求级字段原样存在，且不存在于任何嵌套对象。
  assert.deepEqual(body.page_state, PAGE)
  assert.equal(body.generation_hint, HINT)
  const serialized = JSON.stringify(body)
  assert.equal(serialized.match(/REQUEST_SENTINEL_SQL/g)?.length, 1,
    'page_state 的值只应出现一次（顶层），不得 spread 进 context / meta')
  assert.equal(serialized.match(/REQUEST_SENTINEL_HINT/g)?.length, 1,
    'generation_hint 的值只应出现一次（顶层）')
  const nested = JSON.stringify({ context: body.context, meta: body.meta ?? null })
  assert.ok(!nested.includes('REQUEST_SENTINEL_SQL') && !nested.includes('REQUEST_SENTINEL_HINT'),
    'context / meta 递归序列化后不得含请求级字段值')
  assert.equal(typeof body.context, 'object', 'context 仍是合法对象，不被请求级字段污染')
  // context spread 反例：把 page_state 展开进 context 会让 secret 出现两次。
  const spread = JSON.stringify({ ...body, context: { ...(body.context as object), ...PAGE } })
  assert.ok(spread.match(/REQUEST_SENTINEL_SQL/g)!.length >= 2,
    '守卫自身的 context-spread 反例必须能被计数判据识别（自证）')
  // meta.page_state 反例。
  const meta = JSON.stringify({ ...body, meta: { page_state: PAGE } })
  assert.ok(meta.match(/REQUEST_SENTINEL_SQL/g)!.length >= 2,
    '守卫自身的 meta 反例必须能被计数判据识别（自证）')
})
check('4.2b S4 streamAssistant 只发一个 /stream POST（fetch spy 形状）', () => {
  // 行为级 spy 的源码态：/stream 的 fetch 调用只有一处，且 body 由纯函数产出。
  assert.match(streamApi, /fetch\(`\$\{BASE\}\/stream`/)
  assert.match(streamApi, /body:\s*JSON\.stringify\(buildAssistantStreamBody\(/)
  const fetchCalls = streamApi.match(/await fetch\(/g)?.length ?? 0
  assert.equal(fetchCalls, 1, 'streamAssistant 不得在别处另发写请求')
  assert.ok(!/\.request\(/.test(streamApi), 'api.request 等任意 request 调用不得出现在 /stream 客户端')
})
check('4.3 ActionCardState 带 Task 4/5 卡片字段（example_id 允许 null，M2）', () => {
  for (const name of ['apply_target', 'page_token', 'api_id', 'render_ok', 'syntax_notes',
    'sample_output', 'sample_rows', 'row_count', 'capture_suggestions', 'attempts']) {
    assert.ok(new RegExp(`\\b${name}\\??:`).test(cardBody), `ActionCardState 缺少 ${name}`)
  }
})
check('4.3b M2 ActionCardState.example_id 是 number | null（后端表单模式恒发 None）', () => {
  assert.match(cardBody, /example_id\?:\s*number\s*\|\s*null/,
    'example_id 必须允许显式 null：后端表单模式卡 example_id: None')
})
check('4.4 /v2/plan 参数带 page_state、响应带 generation', () => {
  assert.match(planArgs, /page_state\?:\s*Record<string, unknown> \| null/)
  assert.match(planFn, /generation\?:\s*\{\s*capability:\s*string;\s*page_kind\?:\s*string \| null\s*\} \| null/)
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
