/**
 * Task 7 守卫：ExampleEditor 通过页面桥暴露请求级 page_state，旧抽屉入口清零。
 *
 * 源码层断言负责 SFC 接线；loadSampleVarValues 用真实 api client 的注入桩做行为断言，
 * 守卫必须能报告「实现不存在」而不是在顶层 import 阶段崩溃：
 * 真函数用动态 import 取；缺失时行为断言整体红，源码断言仍逐条执行。
 * 跑法：cd frontend && node --experimental-strip-types scripts/example-editor-page-state.test.mts
 */
import './register-guard-hook.mjs'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const src = read('src/components/workbench/ExampleEditor.vue')
const utils = existsSync(`${root}src/utils/sampleVars.ts`)
  ? read('src/utils/sampleVars.ts')
  : ''
const bridge = read('src/stores/assistantPageBridge.ts')
const streamApi = read('src/api/aiAssistant.ts')
const planApi = read('src/api/aiAssistantV2.ts')
const pkg = JSON.parse(read('package.json'))

let pass = 0
let fails = 0
const tasks: Array<() => Promise<void>> = []
function check(label: string, fn: () => void | Promise<void>) {
  tasks.push(() => Promise.resolve().then(fn).then(
    () => { pass++; console.log(`✓ ${label}`) },
    (e) => { fails++; console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`) },
  ))
}
const test = check
const { listVariables } = await import('../src/api/bank.ts')
const { default: apiClient } = await import('../src/api/client.ts')
const sampleVars = await import('../src/utils/sampleVars.ts').catch((e) => {
  console.error(`✗ sampleVars.ts 可导入：${(e as Error).message.split('\n')[0]}`)
  return { loadSampleVarValues: async () => { throw new Error('sampleVars.ts 不存在') } }
})
const { loadSampleVarValues } = sampleVars

/** 去注释后取 <script setup> 正文；防注释里的旧符号或未来留档文字骗过断言。 */
function scriptBody(sfc: string): string {
  const start = sfc.indexOf('<script setup')
  const open = sfc.indexOf('>', start)
  const end = sfc.indexOf('</script>', open)
  const text = sfc.slice(open + 1, end)
  const sf = ts.createSourceFile('component.ts', text, ts.ScriptTarget.ES2022, true)
  const printer = ts.createPrinter({ removeComments: true })
  return sf.statements.map((node) => printer.printNode(ts.EmitHint.Unspecified, node, sf)).join('\n')
}
const code = scriptBody(src)

// ---- 1) 新 provider：注册、注销、键集合、label / readonly / 重注册 ----
test('1.1 引用页面桥、样例变量工具与挂载/卸载生命周期', () => {
  assert.match(code, /import\s*\{[^}]*useAssistantPageBridgeStore[^}]*\}\s*from\s*'@\/stores\/assistantPageBridge\.ts'/)
  assert.match(code, /import\s+type\s+\{[^}]*PageState[^}]*\}\s+from\s+'@\/stores\/assistantPageBridge\.ts'/)
  assert.match(code, /import\s*\{[^}]*loadSampleVarValues[^}]*\}\s*from\s*'@\/utils\/sampleVars\.ts'/)
  assert.match(code, /onBeforeUnmount\(/)
  assert.match(code, /onMounted\(/)
})
test('1.2 注册 example_editor provider 且注销句柄生效', () => {
  assert.match(code, /registerPage\(/)
  assert.match(code, /kind:\s*'example_editor'/)
  assert.match(code, /let\s+unregisterPage\s*:\s*\(\(\)\s*=>\s*void\)\s*\|\s*null\s*=\s*null/)
  const unmount = code.match(/onBeforeUnmount\(\(\)\s*=>\s*\{[\s\S]*?\n\}\)/g)?.join('\n') ?? ''
  assert.match(unmount, /unregisterPage\?\.\(\)/)
})
test('1.3 getState 返回 §4 全部键，page_token 由 bridge 注入', () => {
  const body = code.match(/function\s+getPageState\(\)[^]*?\n\}/)?.[0] ?? ''
  assert.ok(body.length > 0, '能切出 getPageState 函数体')
  for (const key of ['project_id', 'api_id', 'example_id', 'response_format',
    'current_body', 'selection', 'sample_vars', 'readonly']) {
    assert.match(body, new RegExp(`\\b${key}\\b`), `page_state 缺少 ${key}`)
  }
  assert.match(body, /return\s*\{[\s\S]*kind:\s*'example_editor'/)
  assert.match(bridge, /page_token:\s*entry\.token/)
})
test('1.4 label 用指定 i18n 键，readonly 追加文案；名称/方法/路径变化同 id 重注册', () => {
  assert.match(code, /t\('aiAssistant\.pageTemplateChip',\s*\{\s*method: props\.apiMethod,\s*path: props\.apiPath,\s*name: props\.modelValue\?\.name,\s*\}\)/)
  assert.match(code, /props\.readonly\s*\?\s*`\$\{[^}]+\}\s*\$\{t\('aiAssistant\.pageReadonly'\)\}`\s*:/)
  assert.match(code, /watch\(\s*\[[\s\S]*?\(\)\s*=>\s*props\.modelValue\?\.name[\s\S]*?\(\)\s*=>\s*props\.apiMethod[\s\S]*?\(\)\s*=>\s*props\.apiPath[\s\S]*?\],[\s\S]*?registerExamplePage[\s\S]*?\)/)
  assert.match(code, /const pageBridgeId = computed\(\(\) => `example-editor-\$\{[^}]+\}-\$\{[^}]+\}`\)/)
  assert.match(code, /registerPage\(pageBridgeId\.value,/)
})
test('1.5 apply 复用 onAiApply 映射，readonly 失败关闭、未知 mode 不误保存', () => {
  const body = code.match(/apply: async \(mode: ApplyMode, payload: ApplyPayload\): Promise<ApplyResult> => \{[\s\S]*?\n    \},/)?.[0] ?? ''
  assert.ok(body.length > 0, '能切出 provider.apply 函数体')
  assert.match(body, /if\s*\(props\.readonly\)\s*return\s*\{\s*ok:\s*false,\s*reason:\s*'readonly'\s*\}/)
  assert.match(body, /if \(mode !== 'buffer' && mode !== 'save' && mode !== 'trial'\)/)
  assert.match(body, /const applyMode = mode === 'buffer' \? 'editor' : mode === 'trial' \? 'try' : 'save'/)
  assert.match(body, /return await onAiApply\(payload\.body, applyMode\)/)
})
test('1.6 apply 传递 onAiApply 的真结果，不把取消/保存失败谎报为成功', () => {
  assert.match(code, /async function onAiApply\(template: string, mode: 'editor' \| 'try' \| 'save'\): Promise<ApplyResult>/)
  const body = code.match(/async function onAiApply\([^]*?\n\}/)?.[0] ?? ''
  assert.ok(body.length > 0, '能切出 onAiApply 函数体')
  assert.match(body, /if \(props\.readonly && mode !== 'editor'\) \{[\s\S]*?return \{ ok: false, reason: 'readonly' \}/)
  assert.match(body, /if \(!ok\)\s*return \{ ok: false, reason: 'cancelled' \}/)
  assert.match(body, /return \{ ok: false, reason: 'save_failed' \}/)
  assert.ok((body.match(/return \{ ok: true \}/g) ?? []).length >= 2, 'editor 与保存成功各自返回 ok:true')
})

// ---- 2) R41：xml/html/asset 必须收敛为 json，text 保留 text ----
test('2.1 response_format 是二值收敛表达式而非 responseFormat.value 直接透传', () => {
  assert.match(code, /response_format: responseFormat\.value === 'text' \? 'text' : 'json'/)
  assert.ok(!/response_format:\s*responseFormat\.value\s*[,}]/.test(code), '不许直接透传前端五值格式')
})
/** 真执行 getPageState 的 response_format 表达式：通过 TS 转译一小段纯函数。 */
function responseFormatOf(value: string): 'json' | 'text' {
  const expression = /response_format:\s*([^,\n]+),/.exec(code)?.[1] ?? ''
  assert.ok(expression.length > 0, '能提取 response_format 表达式')
  const js = ts.transpileModule(
    `export const pick = (responseFormat) => (${expression});`,
    { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } },
  ).outputText
  const url = `data:text/javascript,${encodeURIComponent(js)}`
  // 同步 import 不可用；这里从转译产物取回纯表达式，用同源变量执行。
  const body = ts.createSourceFile('expression.ts', expression, ts.ScriptTarget.ES2022, true)
  assert.equal(body.parseDiagnostics.length, 0, 'response_format 表达式能被 TypeScript 解析')
  const fn = new Function('responseFormat', `return (${expression});`)
  assert.ok(url.includes('pick'), '转译产物存在')
  return fn({ value }) as 'json' | 'text'
}
test('2.2 json/text/xml/html/asset 五值按后端 Literal 收敛', () => {
  assert.equal(responseFormatOf('json'), 'json')
  assert.equal(responseFormatOf('text'), 'text')
  for (const value of ['xml', 'html', 'asset']) assert.equal(responseFormatOf(value), 'json', `${value} 必须收敛为 json`)
})

// ---- 3) selection 由 getState 暴露，bridge 随 page_state 发送 ----
test('3.1 当前选区来自双编辑器的 getSelectionInfo，只发 text', () => {
  assert.match(code, /const\s+activeEditor\s*=\s*expandEditorRef\.value\s*&&\s*expandVisible\.value[\s\S]*?expandEditorRef\.value\s*:\s*editorRef\.value/)
  assert.match(code, /activeEditor\?\.getSelectionInfo\?\.\(\)/)
  assert.match(code, /selection:\s*selection\s*\?\s*\{\s*text:\s*selection\.text\.slice\(0,\s*2000\)\s*\}\s*:\s*null/)
})
test('3.2 当前 BASE 的 /stream 与 /v2/plan 契约都接收 page_state；本任务不更改发送链', () => {
  assert.match(streamApi, /page_state\?:/)
  assert.match(planApi, /page_state\?:/)
  assert.match(streamApi, /page_state:\s*payload\.page_state/)
  assert.ok(!/page_state[\s\S]{0,200}(localStorage|sessionStorage)/.test(streamApi))
})

// ---- 4) 旧抽屉入口逐项双向清零，必要旧机制保留 ----
test('4.1 R13/F1：旧状态、轮询、定时器、导入与挂载全部不在源码正文里', () => {
  for (const old of [
    'AiAssistDrawer', 'onOpenAiDrawer', 'aiVisible', 'aiRunning', 'aiNotifyCount',
    'notifyCountOf', 'aiEnabled', 'loadAiEnabled', 'aiStatus', 'useAssistantStore',
    'aiNotifyTimer', 'refreshAiNotify', 'readUnread', 'readTasks', 'startAiNotify',
    'stopAiNotify', 'checkTaskSilent', 'aiNotify',
  ]) {
    assert.ok(!new RegExp(`\\b${old}\\b`).test(code), `旧 AI 抽屉符号未清零：${old}`)
  }
  assert.ok(!/onMounted\(\s*loadAiEnabled\s*\)/.test(code))
  assert.ok(!/<ai-assist-drawer\b/.test(src), '模板不得再挂载旧 AI 抽屉')
  assert.ok(!src.includes('aiIntentLabel'), '本文件原本 0 命中的文案键不得误增')
  assert.match(code, /aiFilledEditor/)
  assert.match(code, /function\s+onAiApply\(/)
})
test('4.2 旧面板文件与 aiNotify 工具已删除', () => {
  for (const file of [
    'src/components/workbench/AiAssistDrawer.vue',
    'src/components/common/AiPanelShell.vue',
    'src/components/workbench/AiSourceSelect.vue',
    'src/utils/aiNotify.ts',
  ]) {
    assert.equal(existsSync(`${root}${file}`), false, `${file} 应已随旧面板删除`)
  }
  assert.ok(!/\breadTasks\b/.test(code), 'ExampleEditor 不再调用 readTasks')
})

// ---- 5) 样例变量工具：源码形状 + 真函数行为 ----
test('5.1 sampleVars.ts 存在，使用 listVariables、200 页大小、20 页上限和 masked 默认值', () => {
  assert.match(utils, /import\s*\{[^}]*listVariables[^}]*\}\s*from\s*'@\/api\/bank\.ts'/)
  assert.match(utils, /const PAGE_SIZE = 200/)
  assert.match(utils, /pageSize: PAGE_SIZE/)
  assert.match(utils, /MAX_PAGES\s*=\s*20/)
  assert.ok(!/masked:\s*(true|false)/.test(utils), 'masked 保持默认 false，不手写覆盖')
  assert.match(utils, /silent:\s*true/)
  assert.match(utils, /value\s*==\s*null/)
  assert.match(utils, /MAX_VALUE_LENGTH = 500/)
  assert.match(utils, /\.slice\(0, MAX_VALUE_LENGTH\)/)
  assert.match(utils, /MAX_ITEMS\s*=\s*50/)
  assert.match(utils, /catch/)
  assert.ok(!/localStorage|sessionStorage|console\./.test(utils), '样例变量只用于本地试运行，不落库不写日志')
})
test('5.2 interface 必须带 apiId，global 不得带 api_id', () => {
  assert.match(utils, /scope: SampleScope,/)
  assert.match(utils, /scope,/)
  assert.match(utils, /apiId:\s*scope\s*===\s*'interface'\s*\?\s*apiId\s*:\s*undefined/)
  assert.match(utils, /item\.scope\s*!==\s*scope/)
  assert.match(utils, /scope\s*===\s*'interface'\s*&&\s*item\.api_id\s*!==\s*apiId/)
  assert.match(read('src/api/bank.ts'), /api_id:\s*scope\s*===\s*'interface'\s*\?/)
})

type Row = { name: string; value?: string | null; scope: 'global' | 'interface'; api_id?: number | null }
type Page = { items: Row[]; total: number }
const realGet = apiClient.get
/** 替换真实 api client 的函数属性；finally 字节级还原 descriptor/值。 */
async function withList<T>(
  pages: Page[] | ((query: Record<string, unknown>, call: number) => Promise<Page> | Page),
  run: (calls: Array<Record<string, unknown>>) => Promise<T>,
): Promise<T> {
  const calls: Array<Record<string, unknown>> = []
  const desc = Object.getOwnPropertyDescriptor(apiClient, 'get')
  apiClient.get = (async (_url: string, config: { params?: Record<string, unknown> }) => {
    const query = config?.params ?? {}
    calls.push({ ...query })
    const page = typeof pages === 'function'
      ? await pages(query, calls.length)
      : pages[Math.min(calls.length - 1, pages.length - 1)]
    return { data: page }
  }) as typeof apiClient.get
  try { return await run(calls) }
  finally {
    if (desc) Object.defineProperty(apiClient, 'get', desc)
    else apiClient.get = realGet
  }
}
const row = (name: string, value: string | null, scope: Row['scope'], api_id: number | null = null): Row =>
  ({ name, value, scope, api_id })

test('5.3 跨 scope / 跨 api_id 同名：只收本命名空间且 api_id 相等的名单内变量', async () => {
  await withList([
    {
      total: 5, items: [
        row('token', 'iface-7', 'interface', 7),
        row('token', 'iface-8', 'interface', 8),
        row('token', 'global-wrong', 'global', null),
        row('other', 'not-in-list', 'interface', 7),
        row('nil', null, 'interface', 7),
      ],
    },
  ], async (calls) => {
    const got = await loadSampleVarValues(3, ['token', 'nil'], 'interface', 7)
    assert.deepEqual(got, { token: 'iface-7' })
    assert.equal(calls.length, 1)
    assert.equal(calls[0].scope, 'interface')
    assert.equal(calls[0].api_id, 7)
    assert.equal(calls[0].page_size, 200)
  })
})
test('5.4 global 不带 api_id，且拒绝 interface 行混入', async () => {
  await withList([{ total: 2, items: [row('token', 'global-ok', 'global', null), row('token', 'iface-wrong', 'interface', 7)] }],
    async (calls) => {
      assert.deepEqual(await loadSampleVarValues(3, ['token'], 'global'), { token: 'global-ok' })
      assert.equal(calls[0].scope, 'global')
      assert.equal(calls[0].api_id, undefined)
    })
})
test('5.5 分页漏拉：200 满页 + 次页短页按 total 拉全，并截 500', async () => {
  const first = Array.from({ length: 200 }, (_, i) => row(`v${i}`, `x${i}`, 'interface', 7))
  const second = [{ name: 'v200', value: 'y'.repeat(700), scope: 'interface' as const, api_id: 7 }]
  const names = Array.from({ length: 201 }, (_, i) => `v${i}`)
  await withList([{ items: first, total: 201 }, { items: second, total: 201 }], async (calls) => {
    const got = await loadSampleVarValues(3, names.slice(199), 'interface', 7)
    assert.equal(calls.length, 2, '翻到第二页，不漏 v200')
    assert.equal(calls[0].page, 1)
    assert.equal(calls[1].page, 2)
    assert.equal(got.v199, 'x199', '第一页尾部命中名单')
    assert.equal(got.v200, 'y'.repeat(500), '次页超长值截到 500')
    assert.equal(Object.keys(got).length, 2)
  })
})
test('5.6 请求失败降级：保留已收集值，不让 currentState/注册抛异常', async () => {
  let call = 0
  const first = Array.from({ length: 200 }, (_, i) => row(`a${i}`, 'A', 'global', null))
  await withList((_q, n) => {
    call = n
    if (n === 1) return { total: 400, items: first }
    throw new Error('403')
  }, async () => {
    const got = await loadSampleVarValues(3, ['a0', 'a399'], 'global')
    assert.deepEqual(got, { a0: 'A' }, '第二页失败时保留第一页已收集值')
    assert.equal(call, 2, '未满 50 项时确实翻到第二页并触发失败降级')
  })
})
test('5.7b 请求失败降级：首轮未收集到值也返回空对象而不抛异常', async () => {
test('5.8 双命名空间合计 ≤50，interface 优先且 ExampleEditor 调用真收敛函数', () => {
  const limit = sampleVars.limitSampleVars
  assert.equal(typeof limit, 'function', 'sampleVars.ts 导出 limitSampleVars')
  const iface = Object.fromEntries(Array.from({ length: 60 }, (_, i) => [`i${i}`, `I${i}`]))
  const global = Object.fromEntries(Array.from({ length: 40 }, (_, i) => [`g${i}`, `G${i}`]))
  const capped = limit(iface, global)
  assert.equal(Object.keys(capped.interface).length, 50, 'interface 占满 50 项配额')
  assert.equal(capped.interface.i0, 'I0')
  assert.equal(capped.interface.i49, 'I49')
  assert.ok(!('i50' in capped.interface), 'interface 第 51 项被裁掉')
  assert.equal(Object.keys(capped.global).length, 0, 'interface 占满后 global 为空')
  const shortIface = Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`i${i}`, `I${i}`]))
  const capped2 = limit(shortIface, global)
  assert.equal(Object.keys(capped2.interface).length, 20)
  assert.equal(Object.keys(capped2.global).length, 30, 'global 只补剩余 30 项配额')
  assert.equal(capped2.global.g29, 'G29')
  assert.ok(!('g30' in capped2.global), '超出合计 50 的 global 值不进入请求级载荷')
  assert.match(utils, /export function limitSampleVars/)
  assert.match(code, /import\s*\{[^}]*limitSampleVars[^}]*\}\s*from\s*'@\/utils\/sampleVars\.ts'/)
  assert.match(code, /sampleVars\.value = limitSampleVars\(interfaceValues, globalValues\)/)
})
  await withList(() => { throw new Error('403') }, async (calls) => {
    assert.deepEqual(await loadSampleVarValues(3, ['a'], 'global'), {})
    assert.equal(calls.length, 1)
  })
})
test('5.7 显式请求上限：异常服务端总返回满页时最多 20 页且不无限循环', async () => {
  const full = Array.from({ length: 200 }, (_, i) => row(`v${i}`, `${i}`, 'global', null))
  await withList(() => ({ items: full, total: 1_000_000 }), async (calls) => {
    const got = await loadSampleVarValues(3, ['not-present'], 'global')
    assert.equal(calls.length, 20, '异常 total 下恰好停在 MAX_PAGES=20')
    assert.equal(calls[0].page, 1)
    assert.equal(calls[19].page, 20)
    assert.equal(Object.keys(got).length, 0)
  })
})

// ---- 6) 新守卫必须在创建它的提交里注册；一次性选区通道随旧面板删除 ----
test('6.1 package.json 按字面命令注册本守卫且自注册别名钩子，旧 store 字段已删', () => {
  const chain: string = pkg.scripts.test
  assert.match(chain, /node --experimental-strip-types scripts\/example-editor-page-state\.test\.mts/)
  assert.ok(!chain.includes('node --experimental-strip-types --import ./scripts/register-guard-hook.mjs scripts/example-editor-page-state.test.mts'), 'Step 4 字面命令不再要求外部 hook')
  assert.doesNotMatch(read('src/stores/assistant.ts'), /pendingSelection/)
  assert.match(read('src/stores/assistantPageBridge.ts'), /currentState/)
  assert.equal(typeof listVariables, 'function', '前置：真变量列表 API 可导入')
})
test('6.2 守卫自身注册别名钩子，字面无 hook 命令可加载真实 src 模块', () => {
  const guardSrc = read('scripts/example-editor-page-state.test.mts')
  assert.match(guardSrc, /^import '\.\/register-guard-hook\.mjs'/m)
  assert.match(guardSrc, /await import\('\.\.\/src\/api\/client\.ts'\)/)
  assert.match(guardSrc, /await import\('\.\.\/src\/utils\/sampleVars\.ts'\)/)
  assert.ok(!/^import apiClient from '\.\.\/src\/api\/client\.ts'/m.test(guardSrc), '静态导入真模块会早于 hook 生效')
})

for (const run of tasks) await run()
console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
