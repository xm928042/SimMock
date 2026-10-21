// 接线守卫：预览 / hover 两条**读变量表**的链路的 api_id 透传（2026-10-14 二期 Task 10）。
//
// 为什么值得单独守：这条链路少传一个 api_id **不报任何错**——后端对「没带 api 上下文」
// 是**合法**输入（`api_id is None` = 不读接口级），于是 `${vars.interface.x}` 在预览里
// 恒判未定义，而真跑渲染得出。用户照预览去"修"一个本来正确的模板，全程没有任何红。
// 一期返工（fdb02b9）修好了后端与主链路，但**接线**散在四个文件里，改坏一处看不出来。
//
// 本文件钉 7 组：
//   1) 传输层两个 API 的类型声明与映射（previewTemplate.api_id / tryExpression.apiId→api_id）
//   2) ExampleEditor.runPreview 真带 api_id（不是只改了类型）
//   3) ExampleEditor 的 <function-library> 挂载点带 projectId 与 apiId
//   4) FunctionLibrary 声明了这两个 prop
//   5) FunctionLibrary.onRun 真把它们喂给 tryExpression（brief 原文说它连 projectId 都没传）
//   6) VarInput 的 Monaco/hover 分支是**死载体**（全站传 plain）—— 这条不是"守功能"，
//      是把「本 task 刻意不修 VarInput」这个裁决钉在代码里：哪天有人加了非 plain 的
//      用法，这条会红，提醒他同时补 apiId（否则新入口的 hover 恒判未定义）
//   7) 没有残留的旧形态（`projectId:` 直传裸对象那种已废弃写法）

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const read = (...p: string[]) => readFileSync(join(here, '..', ...p), 'utf8')

const tplApi = read('src', 'api', 'template.ts')
const example = read('src', 'components', 'workbench', 'ExampleEditor.vue')
const fnLib = read('src', 'components', 'workbench', 'FunctionLibrary.vue')
const varInput = read('src', 'components', 'workbench', 'VarInput.vue')
const kvEditor = read('src', 'components', 'workbench', 'KvEditor.vue')
const matchCond = read('src', 'components', 'workbench', 'MatchCondRow.vue')

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}
function slice(s: string, from: string, to: string): string {
  const i = s.indexOf(from)
  if (i < 0) return ''
  const j = s.indexOf(to, i + from.length)
  return j < 0 ? s.slice(i) : s.slice(i, j)
}
/** 取一段源码，**先断言这段真的取到了**——否则后面的否定式断言会永真。
 *  本仓记录过这个烂法（`bank-op-run-api-id.test.mts` 的两条：把
 *  `<data-bank-drawer` 改名后 34 条仍全绿）。 */
function sliceOrFail(s: string, from: string, to: string, label: string): string {
  const got = slice(s, from, to)
  eq(got.length > 0, true, `前置：取到了「${label}」这段源码（否则后续断言永真）`)
  return got
}

// ---- 1) 传输层 ----
eq(
  /api_id\?: number \| null/.test(sliceOrFail(tplApi, 'export function previewTemplate(', 'config?: AxiosRequestConfig', 'previewTemplate 类型声明')), true,
  '★ previewTemplate 的 payload 声明了 api_id',
)
const tryFn = sliceOrFail(tplApi, 'export function tryExpression(', '\n}\n', 'tryExpression 实现')
eq(/apiId\?: number \| null/.test(tryFn), true, '★ tryExpression 的 payload 声明了 apiId')
eq(/api_id: payload\.apiId \?\? undefined/.test(tryFn), true,
  '★ tryExpression 把 apiId 映射成 api_id（null/undefined 都不发键）')

// ---- 2) ExampleEditor.runPreview ----
const runPreview = sliceOrFail(example, 'async function runPreview(', 'validateTemplate(', 'runPreview')
eq(/api_id: props\.modelValue\?\.api_id \?\? null/.test(runPreview), true,
  '★ runPreview 把当前接口的 api_id 喂给 previewTemplate')

// ---- 3) <function-library> 挂载点 ----
const fnMount = sliceOrFail(example, '<function-library', '/>', '<function-library> 挂载点')
eq(/:project-id="props\.projectId/.test(fnMount), true,
  '★ 挂载点把 projectId 传给 FunctionLibrary（brief 原文：它连 projectId 都没传）')
eq(/:api-id="props\.modelValue\?\.api_id/.test(fnMount), true,
  '★ 挂载点把 apiId 传给 FunctionLibrary（漏了 = 函数库试运行里 ${vars.interface.x} 恒未定义）')

// ---- 4) FunctionLibrary 的 props ----
const fnProps = sliceOrFail(fnLib, 'const props = defineProps<{', '}>()', 'FunctionLibrary props')
eq(/projectId\?: number \| null/.test(fnProps), true, '★ FunctionLibrary 声明了 projectId prop')
eq(/apiId\?: number \| null/.test(fnProps), true, '★ FunctionLibrary 声明了 apiId prop')

// ---- 5) FunctionLibrary.onRun 真喂进去 ----
const fnOnRun = sliceOrFail(fnLib, 'async function onRun(', 'function formatResult', 'FunctionLibrary.onRun')
eq(/projectId: props\.projectId/.test(fnOnRun), true,
  '★ onRun 把 projectId 喂给 tryExpression')
eq(/apiId: props\.apiId/.test(fnOnRun), true,
  '★ onRun 把 apiId 喂给 tryExpression')

// ---- 6) VarInput 的 hover 分支是死载体（记录"本 task 刻意不修"这个裁决）----
// VarInput 的 Monaco 分支（hover 回显走的那条）渲染条件是 `monacoOk && !plain`，
// 而全站三个挂载点都传 plain → 分支不可达。plan 已把这条判据订正为"无活载体"。
const monacoBranch = sliceOrFail(varInput, '<div v-if="monacoOk', '</div>', 'VarInput Monaco 分支')
eq(/!plain/.test(monacoBranch), true,
  '前置：Monaco/hover 分支的渲染条件含 !plain（它是 hover 的唯一载体）')
const plainSites = [
  ...kvEditor.matchAll(/<VarInput[\s\S]*?\/>/g),
  ...matchCond.matchAll(/<VarInput[\s\S]*?\/>/g),
].map((m) => m[0])
eq(plainSites.length > 0, true, '前置：找得到 VarInput 的挂载点（找不到 = 正则过期，后面永真）')
eq(plainSites.every((s) => /(^|\s)plain(\s|\/|$)/.test(s)), true,
  '★ VarInput 的每个挂载点都传 plain（= Monaco/hover 分支不可达，本 task 不修它的 apiId）')

// ---- 7) 调用点普查：没有"半截"的 tryExpression 调用 ----
// 半截 = 传了 expression/request 却**没传 projectId**（该入口的 ${vars.*} 恒判未定义，
// 且后端不报错）。VarInput 那条是唯一豁免：它的调用点在 Monaco/hover 分支里，而该
// 分支全站不可达（第 6 组已钉）—— 所以它今天没有活载体。哪天第 6 组红了，这里会
// 连同红，提醒补 VarInput 的 projectId/apiId（brief 原本要修的就是它）。
const sources = [['ExampleEditor', example], ['FunctionLibrary', fnLib], ['VarInput', varInput]] as const
const sites: { file: string; body: string }[] = []
for (const [file, src] of sources) {
  const needle = 'tryExpression({'
  let at = src.indexOf(needle)
  while (at >= 0) {
    sites.push({ file, body: src.slice(at, at + 400) })
    at = src.indexOf(needle, at + needle.length)
  }
}
eq(sites.length >= 2, true, '前置：找得到 tryExpression 的调用点（找不到 = 断言永真）')
for (const { file, body } of sites) {
  eq(/projectId/.test(body), true, `★ ${file} 的 tryExpression 调用点带了 projectId`)
}
// 可达的两个入口（ExampleEditor 的实时预览走 previewTemplate，FunctionLibrary 走
// tryExpression）都必须带 apiId —— 唯一不带的是 VarInput 那条死分支。
const reachable = sites.filter((x) => x.file !== 'VarInput')
eq(reachable.length > 0, true, '前置：至少有一个可达的 tryExpression 调用点')
for (const { file, body } of reachable) {
  eq(/apiId/.test(body), true, `★ ${file} 的可达调用点带了 apiId`)
}
eq(
  sites.some((x) => x.file === 'VarInput'), true,
  '前置：VarInput 那条仍在（它的缺席意味着第 6 组的"死载体"结论要重审）',
)

// ---- 第 8 组：预览必须把「示例真实格式」传给后端（第 88 轮审计 N6-1） ----
// 背景：后端按 Content-Type 决定走不走 JSON 渲染，预览若只按内容嗅探，
// 会出现「预览绿、真跑 500」。修法依赖前端传 is_json / format 两个字段 ——
// 这两个字段一旦被删，`npm test` 与 `vue-tsc` 都发现不了（变异实测过），
// 所以必须在这里钉住。
{
  const ex = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
  const start = ex.indexOf('previewTemplate({')
  eq(start > 0, true, '前置：找到 previewTemplate 调用点')
  const slice = ex.slice(start, ex.indexOf('})', start) + 2)
  eq(/is_json:\s*effectiveIsJson\.value/.test(slice), true,
    '★ 预览请求必须带 is_json: effectiveIsJson.value（删了 = N1-b 的假红线回归）')
  eq(/format:\s*responseFormat\.value/.test(slice), true,
    '★ 预览请求必须带 format: responseFormat.value（删了 = asset 预览 0 红线、真跑 500）')
  eq(/const effectiveIsJson = computed\(/.test(ex), true,
    '★ effectiveIsJson 必须存在（它是上面两个字段的唯一数据源）')
}

if (fails) {
  console.error(`\n接线守卫失败：${fails} / ${checks} 条`)
  process.exit(1)
}
console.log(`全部通过（preview-vars-api-id-wiring：${checks} 条断言）`)
