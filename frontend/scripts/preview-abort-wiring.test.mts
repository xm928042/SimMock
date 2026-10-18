/**
 * 预览 abort 的接线守卫（2026-10-18 第 3 轮审计 P1-1 / P1-2）。
 *
 * ## 为什么必须单独守
 * `56090d3` 给 ExampleEditor 加了 AbortController（新预览打断旧的在途请求）、
 * 给 FunctionLibrary 的「试运行」补了 catch。这两处都是 **.vue 里的 JS 逻辑**，
 * 而本仓前端测试只有 `node --experimental-strip-types` 跑 `scripts/*.mts`
 * 的纯逻辑件，**无法 import .vue**。结果是：删掉 `previewAbort?.abort()`、
 * 删掉两处 `signal: abort.signal`、把 catch 退回只有 finally ——
 * `npm test` **全绿、退出码 0**（第 3 轮实测三个变异均如此）。
 * 这与 `956cfc6` 自己指控的"6 条测试全在测自造 wrapper"是同型问题，只是换到了前端。
 *
 * 范式沿用 `preview-vars-api-id-wiring.test.mts`：读真源码做文本断言，
 * 且 `sliceOrFail` **先断言切片取到了** —— 否则否定式断言会永真
 * （本仓记录过：`bank-op-run-api-id.test.mts` 把 `<data-bank-drawer` 改名后
 * 34 条仍全绿）。
 *
 * ## 顺带守住的失效模式（P1-2）
 * abort 时 previewData 走"沿用一个旧 preview.value"分支。若上一轮是失败态，
 * 那条**无行号**的 preview 红线会跨轮残留 —— 用户已修好模板，只要不再打字，
 * "变量未定义"就一直钉在编辑器里。（带行号的 validate marker 不残留：
 * `issues.value = validateIssues` 是整体替换。）
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/preview-abort-wiring.test.mts
 */

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const read = (...p: string[]) => readFileSync(join(here, '..', ...p), 'utf8')

const example = read('src', 'components', 'workbench', 'ExampleEditor.vue')
const fnLib = read('src', 'components', 'workbench', 'FunctionLibrary.vue')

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
function sliceOrFail(s: string, from: string, to: string, label: string): string {
  const got = slice(s, from, to)
  eq(got.length > 0, true, `前置：取到了「${label}」这段源码（否则后续断言永真）`)
  return got
}

// ---- 1) 那个"沿用旧值"的三元：abort 分支必须显式清掉 preview 的 error ----
// 这是 P1-2 的根源：`? preview.value ?? {...}` 会把上一轮的红线交给下一轮。
const previewTernary = sliceOrFail(
  example, 'const previewData =', 'preview.value = previewData', 'previewData 三元',
)
eq(
  /abort\.signal\.aborted/.test(previewTernary), true,
  '★ previewData 的三元里有 abort 判定分支',
)
eq(
  /error:\s*null/.test(previewTernary), true,
  '★ abort 分支显式给 error: null —— 否则上一轮的红线跨轮残留（P1-2）',
)
eq(
  /preview\.value\s*as\s*PreviewResult/.test(previewTernary), false,
  '★ abort 分支**不许**沿用旧 preview.value：旧值可能是上一轮的失败态',
)

// ---- 2) runPreview 里真的 new AbortController 并 abort 上一个 ----
const runPreview = sliceOrFail(example, 'async function runPreview(', 'preview.value = previewData', 'runPreview')
eq(/previewAbort\?\.abort\(\)/.test(runPreview), true,
  '★ runPreview 先 abort 上一个在途预览（删了 = 快速打字时在途请求堆积）')
eq(/new AbortController\(\)/.test(runPreview), true,
  '★ 每轮新建 AbortController')

// ---- 3) 两个请求都带上 signal ----
const bothCalls = sliceOrFail(runPreview, 'previewTemplate(', '])', 'preview + validate 两个调用')
eq(/signal:\s*abort\.signal/.test(bothCalls), true,
  '★ previewTemplate 带 signal')
eq(
  (bothCalls.match(/signal:\s*abort\.signal/g) ?? []).length >= 2, true,
  '★ validateTemplate 也带 signal（只 abort preview 不够：validate 同样占渲染池）',
)

// ---- 4) 卸载时清理 ----
const unmount = sliceOrFail(example, 'onBeforeUnmount(', '})', 'onBeforeUnmount 清理')
eq(/previewAbort\?\.abort\(\)/.test(unmount), true,
  '★ 卸载时 abort：组件没了请求还在跑 = 浪费渲染池 + 往已销毁的 ref 写值')

// ---- 5) FunctionLibrary「试运行」的 catch ----
const fnOnRun = sliceOrFail(fnLib, 'async function onRun(', 'function formatResult', 'FunctionLibrary.onRun')
eq(/} catch \(e: any\) \{/.test(fnOnRun), true,
  '★ onRun 有 catch（只有 finally 时 429/网络错会让 result 留着上一次的旧值）')
eq(/result\.value = /.test(fnOnRun.split('} catch ')[1] ?? ''), true,
  '★ catch 里给 result 写了错误态（否则用户看到的是上一次的旧结果）')

// ---- 6) FunctionLibrary「试运行」的**迟到的旧响应不许覆盖新响应**（P1-3）----
// 连点三次「试运行」时完成顺序不一定是点击顺序（晚发先至）。若 `result.value`
// 无条件写入，用户最终看到的是**第一次点**的那个表达式的结果 —— 而没有任何
// 错误发生（200 也能复现）。`tryExpression` 的签名**没有 config 参数**
// （见 api/template.ts），所以这条路无法用 abort 止损，只能靠请求序号。
eq(/if \(mySeq === resultSeq\) result\.value = data/.test(fnOnRun), true,
  '★ result.value = data 必须被 mySeq === resultSeq 守着（迟到的旧响应丢弃）。M21 变异（改回无条件写入）下，原来那条"存在性断言"仍然全绿')
eq(/const mySeq = \+\+resultSeq/.test(fnLib), true,
  '★ 每轮 onRun 取一个递增序号（没有它就没有"哪一轮是最新"可言）')
eq(/if \(mySeq === resultSeq\) running\.value = false/.test(fnLib), true,
  '★ finally 里也只有最新一轮能解除运行态（迟到响应当前解锁 = 按钮假可用）。M23 变异下这条红')
// 「试运行」按钮在运行中禁用：连点是晚发先至的源头。用宽松正则匹配整行
// （`:disabled` 与 `@click` 的先后顺序不重要，写成 [^>]* 兜住两种写法）。
eq(
  /<el-button[^>]*:disabled="running"[^>]*@click="onTry/.test(fnLib)
  || /<el-button[^>]*@click="onTry[^>]*:disabled="running"/.test(fnLib), true,
  '★ 「试运行」按钮在运行中禁用（只有「运行」按钮原本就有 :loading）')

// ---- 7) 报告 ----
if (fails === 0) {
  console.log(`全部通过（preview-abort-wiring：${checks} 条断言）`)
  process.exit(0)
}
console.error(`\n${fails}/${checks} 条失败`)
process.exit(1)
