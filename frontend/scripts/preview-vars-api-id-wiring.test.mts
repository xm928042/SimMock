// 接线守卫：预览 / hover 两条**读变量表**的链路的 api_id 透传（2026-10-14 二期 Task 10）。
//
// 为什么值得单独守：这条链路少传一个 api_id **不报任何错**——后端对「没带 api 上下文」
// 是**合法**输入（`api_id is None` = 不读接口级），于是 `${vars.interface.x}` 在预览里
// 恒判未定义，而真跑渲染得出。用户照预览去"修"一个本来正确的模板，全程没有任何红。
// 一期返工（fdb02b9）修好了后端与主链路，但**接线**散在四个文件里，改坏一处看不出来。
//
// 本文件钉 8 组：
//   1) 传输层两个 API 的类型声明与映射（previewTemplate.api_id / tryExpression.apiId→api_id）
//   2) ExampleEditor.runPreview 真带 api_id（不是只改了类型）
//   3) ExampleEditor 的 <function-library> 挂载点带 projectId 与 apiId
//   4) FunctionLibrary 声明了这两个 prop
//   5) FunctionLibrary.onRun 真把它们喂给 tryExpression
//   6) VarInput 的 Monaco 分支仍无活载体，而 **plain 分支是 Task 8 激活的活悬浮路径**：
//      必须存在 mousemove / .var-hover-card / 共享 previewEntry，且调用带 apiId。
//      旧断言「hover 是死分支」已被这条替换 —— 不能删掉断言让活跃路径裸奔。
//   7) 共享预览入口：api/varPreview.ts 的 tryExpression 调用带 projectId+apiId，
//      两个输入组件都 import 它（禁止第二份实现）
//   8) 没有残留的旧形态（`projectId:` 直传裸对象那种已废弃写法）

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const read = (...p: string[]) => readFileSync(join(here, '..', ...p), 'utf8')

const tplApi = read('src', 'api', 'template.ts')
const example = read('src', 'components', 'workbench', 'ExampleEditor.vue')
const fnLib = read('src', 'components', 'workbench', 'FunctionLibrary.vue')
const varInput = read('src', 'components', 'workbench', 'VarInput.vue')
const varTextArea = read('src', 'components', 'workbench', 'VarTextArea.vue')
const varPreview = read('src', 'api', 'varPreview.ts')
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

// ---- 6) VarInput：Monaco 分支仍无活载体，plain 分支是 Task 8 激活的活悬浮路径 ----
// Monaco 分支（曾经的"唯一 hover 载体"）渲染条件是 `monacoOk && !plain`，而全站挂载点
// 都传 plain → 它仍不可达。Task 8 把悬浮搬到了 plain 分支：这里必须钉**活路径**，
// 不能再留一句「hover 是死分支」把新实现当空气。
const monacoBranch = sliceOrFail(varInput, '<div v-if="monacoOk', '</div>', 'VarInput Monaco 分支')
eq(/!plain/.test(monacoBranch), true,
  '前置：Monaco 分支的渲染条件含 !plain（它仍不是活载体）')
const plainSites = [
  ...kvEditor.matchAll(/<VarInput[\s\S]*?\/>/g),
  ...matchCond.matchAll(/<VarInput[\s\S]*?\/>/g),
].map((m) => m[0])
eq(plainSites.length > 0, true, '前置：找得到 VarInput 的挂载点（找不到 = 正则过期，后面永真）')
eq(plainSites.every((s) => /(^|\s)plain(\s|\/|$)/.test(s)), true,
  '★ VarInput 的每个挂载点都传 plain（Monaco 分支仍不可达；悬浮由 plain 分支承担）')
// ★ Task 8 的活路径（替换旧的"死分支"断言）
// 2026-11-13 评审 I-2：这三条原来对**全文**匹配，被别处同名代码满足而失真：
//   - `var-hover-card` 被 `<style>` 规则满足 → 限定在模板区，且要求 v-if 绑定；
//   - `previewEntry(...props.apiId)` 被 Monaco 调用满足 → 逐调用/按函数体切片；
//   - I-1 的名册并发守卫也在这里钉（projectId + apiId 双快照）。
const varInputTemplate = sliceOrFail(varInput, '<template>', '</template>', 'VarInput 模板区')
eq(/@mousemove="onPlainMouseMove"/.test(varInputTemplate), true,
  '★ plain 分支监听 mousemove（250ms 去抖悬浮的入口）')
eq(/v-if="hoverText"/.test(varInputTemplate) && /class="var-hover-card"/.test(varInputTemplate), true,
  '★ 模板里有受 hoverText 控制的 .var-hover-card（不是靠 <style> 同名类过关）')
const varTextAreaTemplate = sliceOrFail(varTextArea, '<template>', '</template>', 'VarTextArea 模板区')
eq(/class="var-hover-card"/.test(varTextAreaTemplate), true, '★ VarTextArea 模板里有 .var-hover-card')
eq(/class="var-suggest"/.test(varTextAreaTemplate), true, '★ VarTextArea 模板里有候选浮层 .var-suggest')

eq(/from '@\/api\/varPreview'/.test(varInput), true,
  '★ VarInput 的预览取值走共享 api/varPreview（没有第二份 300ms 防抖/缓存实现）')
eq(/from '@\/api\/varPreview'/.test(varTextArea), true,
  '★ VarTextArea 共用同一个 previewEntry')
eq(/from '@\/utils\/varHover'/.test(varTextArea), true,
  '★ VarTextArea 共用 varHover（字符坐标/命中只有一份）')
eq(/from '@\/utils\/varSuggest'/.test(varTextArea), true,
  '★ VarTextArea 共用 varSuggest（片段识别/候选顺序只有一份）')

// I-2（M1）：plain 悬浮在自己的函数体里必须把**发起时的 apiId 快照**传给
// previewEntry。只查全文会被 Monaco 调用满足，所以切片到 showPlainHover。
const plainHoverFn = sliceOrFail(varInput, 'async function showPlainHover(', '\n}\n', 'VarInput.showPlainHover')
eq(/const api = props\.apiId/.test(plainHoverFn), true,
  '★ plain 悬浮触发时快照 apiId（防止切接口后在飞结果串味）')
eq(/previewEntry\([\s\S]*?, pid, api\)/.test(plainHoverFn), true,
  '★ plain 悬浮的 previewEntry 调用带 pid/api 快照（漏了 = 接口级变量恒判未定义/串味）')
eq(/props\.apiId !== api\) return/.test(plainHoverFn), true,
  '★ plain 悬浮返回前校验 apiId 未变（M-2：旧上下文结果不显示）')
eq(/previewEntry\(span\.inner, props\.requestCtx, props\.interfaceVars, props\.projectId, props\.apiId\)/.test(varInput), true,
  '★ Monaco hover 的 previewEntry 调用带 props.apiId')

const areaHoverFn = sliceOrFail(varTextArea, 'async function showHover(', '\n}\n', 'VarTextArea.showHover')
eq(/const api = props\.apiId/.test(areaHoverFn), true,
  '★ VarTextArea 悬浮触发时快照 apiId')
eq(/previewEntry\([\s\S]*?, pid, api\)/.test(areaHoverFn), true,
  '★ VarTextArea 的 previewEntry 调用带 pid/api 快照')
eq(/props\.apiId !== api\) return/.test(areaHoverFn), true,
  '★ VarTextArea 悬浮返回前校验 apiId 未变')

// I-1：名册请求在飞时切接口，A 的 interface 名册不得并进 B。
const rosterFn = sliceOrFail(varInput, 'async function ensurePlainRoster(', '\n}\n', 'VarInput.ensurePlainRoster')
eq(/const api = props\.apiId/.test(rosterFn), true, '★ 名册请求发起时快照 apiId')
eq(/if \(props\.apiId !== api\) return/.test(rosterFn), true,
  '★ 名册响应回来后比对 apiId，不一致不并 interface 名册')
eq(/props\.projectId !== pid\) return/.test(rosterFn), true,
  '★ 名册响应回来后比对 projectId')

// ---- 6b) 中间组件接线：匹配条件 / 响应头的 VarInput 必须同时拿到 apiId 与 projectId ----
// 少了 projectId = `${vars.global.*}` 的 hover 值恒读不到；少了 apiId =
// `${vars.interface.*}` 恒判未定义。两者都是**静默**失效（后端对「没有 api 上下文」
// 是合法输入），所以逐个 VarInput 挂载点钉，而不是只看组件声明了 prop。
const kvVarSites = [...kvEditor.matchAll(/<VarInput[\s\S]*?\/>/g)].map((m) => m[0])
eq(kvVarSites.length, 2, '前置：KvEditor 有两处 VarInput（锁定行 + 普通行）')
for (const [i, site] of kvVarSites.entries()) {
  eq(/(^|\s):api-id="apiId"/.test(site), true, `★ KvEditor 第 ${i + 1} 处 VarInput 收到 :api-id="apiId"`)
  eq(/(^|\s):project-id="projectId"/.test(site), true, `★ KvEditor 第 ${i + 1} 处 VarInput 收到 :project-id="projectId"`)
}
const mcrVarSites = [...matchCond.matchAll(/<VarInput[\s\S]*?\/>/g)].map((m) => m[0])
eq(mcrVarSites.length, 1, '前置：MatchCondRow 有一处 VarInput')
for (const site of mcrVarSites) {
  eq(/(^|\s):api-id="apiId"/.test(site), true, '★ MatchCondRow 的 VarInput 收到 :api-id="apiId"')
  eq(/(^|\s):project-id="projectId"/.test(site), true, '★ MatchCondRow 的 VarInput 收到 :project-id="projectId"')
}

// 组件本身必须声明 apiId prop：模板里写了 `apiId` 但没声明时 Vue 只当 undefined，
// 不报错也不警告 —— 是同一类静默失效。
const kvProps = sliceOrFail(kvEditor, 'const props = defineProps<{', '}>()', 'KvEditor props')
eq(/apiId\?: number \| null/.test(kvProps), true, '★ KvEditor 声明了 apiId prop')
const mcrProps = sliceOrFail(matchCond, 'const props = withDefaults(defineProps<{', '}>(),', 'MatchCondRow props')
eq(/apiId\?: number \| null/.test(mcrProps), true, '★ MatchCondRow 声明了 apiId prop')

// ExampleEditor 的 5 个挂载点（4 张匹配条件表 + 1 张响应头表）都要喂当前接口 id。
// 只改子组件不改父级调用点 = 子组件拿到的永远是 undefined，与没加 apiId 等价。
const eeMatchMounts = [...example.matchAll(/<MatchCondRow\b[\s\S]*?\/>/g)].map((m) => m[0])
eq(eeMatchMounts.length, 4, '前置：ExampleEditor 有 4 个 MatchCondRow 挂载点')
for (const [i, tag] of eeMatchMounts.entries()) {
  eq(/:api-id="props\.modelValue\?\.api_id"/.test(tag), true, `★ 第 ${i + 1} 个 MatchCondRow 挂载点透传 apiId`)
}
const eeKvMounts = [...example.matchAll(/<kv-editor\b[\s\S]*?\/>/g)].map((m) => m[0])
eq(eeKvMounts.length, 1, '前置：ExampleEditor 有 1 个 KvEditor 挂载点')
eq(/:api-id="props\.modelValue\?\.api_id"/.test(eeKvMounts[0] || ''), true,
  '★ 响应头 KvEditor 挂载点透传 apiId')

// ---- 7) 调用点普查：共享预览入口必须把两个 id 都喂给 tryExpression ----
// 半截 = 传了 expression/request 却**没传 projectId/apiId**（该入口的 ${vars.*} 恒判未定义，
// 且后端不报错）。Task 8 把 VarInput 的调用点搬进了 api/varPreview.ts，所以普查对象
// 从「三个组件」变成「组件 + 共享模块」；断言强度不变。
const sources = [['FunctionLibrary', fnLib], ['varPreview', varPreview]] as const
const sites: { file: string; body: string }[] = []
for (const [file, src] of sources) {
  const needle = 'tryExpression({'
  let at = src.indexOf(needle)
  while (at >= 0) {
    sites.push({ file, body: src.slice(at, at + 500) })
    at = src.indexOf(needle, at + needle.length)
  }
}
eq(sites.length >= 2, true, '前置：找得到 tryExpression 的调用点（找不到 = 断言永真）')
for (const { file, body } of sites) {
  eq(/projectId/.test(body), true, `★ ${file} 的 tryExpression 调用点带了 projectId`)
  eq(/apiId/.test(body), true, `★ ${file} 的 tryExpression 调用点带了 apiId`)
}
// 反向：两个输入组件都不许自己再发一份 tryExpression（唯一实现在共享模块里）。
// 这两条是"搬走而不是复制"的判据 —— 复制一份不会报错，只会悄悄漂移。
eq(/tryExpression\(\{/.test(varInput), false,
  '★ VarInput 不再自己发 tryExpression（唯一实现在 api/varPreview.ts）')
eq(/tryExpression\(\{/.test(varTextArea), false,
  '★ VarTextArea 不再自己发 tryExpression（唯一实现在 api/varPreview.ts）')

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
