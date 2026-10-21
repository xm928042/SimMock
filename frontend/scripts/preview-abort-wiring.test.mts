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
// ⚠️ 第 4 轮审计 P1-1：原守卫只钉 `error: null` 与"不含 preview.value"两条，
// **假绿**。实测变异 M-Q（把 abort 分支改成
// `{ ok: true, mode:'auto', output: preview.value?.output ?? '', error: null }`）
// → 19/19 全绿、退出码 0。也就是说：只要 error 是 null，`ok` 和 `output`
// 可以任意引用上一轮的旧值。那比红线残留更坏 —— 没有错误，用户以为新模板
// 已经渲染出来了。判据因此升级为**逐字段全钉**（四个字段都只能是字面量）。
eq(
  /\{\s*ok:\s*false\s*,\s*mode:\s*'auto'\s*,\s*error:\s*null\s*\}/.test(previewTernary), true,
  '★ abort 分支必须是**完整的字面量对象** { ok:false, mode:\'auto\', error:null } —— 四个字段全钉（第 4 轮 P1-1 升级）',
)
// ⚠️ 下面两条必须只看 **abort 分支内部**：`previewTernary` 整体含最后那行
// `preview.value = previewData`，拿整体判"不许出现 preview.value"会恒假失败
// （本轮踩过：切错了范围，红线报的是自己造成的）。
// 先把 `//` 行注释剥掉再取分支：注释里为了讲清楚"不能沿用旧值"会**提到**
// `preview.value` 这个词，拿原文做否定断言必然撞自己的注释（本轮踩过）。
const codeOnly = previewTernary.replace(/^\s*\/\/.*$/gm, '')
const abortBranch = codeOnly.slice(
  codeOnly.indexOf('abort.signal.aborted'),
  codeOnly.lastIndexOf(': ('),
)
eq(abortBranch.length > 0, true, '前置：取到了 abort 分支这段（否则两条否定断言永真）')
eq(
  /output:/.test(abortBranch), false,
  '★ abort 分支**不许**出现 output 字段：有它就能把上一轮的成功输出当成本轮结果（M-Q 变异下原守卫全绿）',
)
eq(
  /preview\.value/.test(abortBranch), false,
  '★ abort 分支**不许**引用 preview.value：旧值可能是上一轮的失败态',
)
// 反向自证：否定式断言要有正样本，否则"切片没取到"也会让它永真。
//   这里正样本就是上面那条（字面量对象真的匹配上了）。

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
// ⚠️ catch 里的写入**也必须被序号守着**（2026-10-18 第 5 轮审计 M33）：
// 变异把 `if (mySeq === resultSeq)` 换成 `if (true)` 时，上面那条仍然全绿 ——
// 原守卫只查"catch 里有 result.value ="，不钉丢弃条件。后果：迟到的错误
// 响应会覆盖新一轮的成功结果（用户看到的是旧 round 的报错）。
eq(
  /\} catch \(e: any\)[\s\S]*?if \(mySeq === resultSeq\)[\s\S]*?result\.value = /.test(fnLib), true,
  '★ catch 里的 result 写入同样被 mySeq === resultSeq 守着（迟到的错误不许覆盖新结果）',
)
// 反向：catch 里不许出现无守卫的写入。
// ⚠️ 判据不能写成 `^\s*result\.value = /m`：`m` 标志让 `^` 匹配任意行首，
// 而 `result.value = {` 那行本身也满足 `^\s*`（本轮踩过，恒假失败）。
// 正确形态是"result.value 的正前方就是 if 守卫"。
const catchCode = fnOnRun
  .slice(fnOnRun.indexOf('} catch (e: any) {'))
  .replace(/^\s*\/\/.*$/gm, '')
eq(
  /if \(mySeq === resultSeq\)\s*\{\s*result\.value = /.test(catchCode), true,
  '★ catch 里 result.value 的正前方必须紧邻 if (mySeq === resultSeq) 守卫',
)
eq(
  /(?<!if \(mySeq === resultSeq\)\s*\{\s*)result\.value = /.test(catchCode), false,
  '★ catch 里不许有裸写的 result.value（没有序号守卫就是迟到的错误能覆盖新结果）',
)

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

// ---- 7) 序号必须跟着**表达式**变，不只是跟着请求变（P1-2，第 4 轮）----
// 第 3 轮加的序号只在 `onRun()` 里 `++resultSeq`。而 `expr` 是 `v-model` 绑定的
// —— 用户**只改输入框、不点运行**时序号不变，在途请求返回后
// `mySeq === resultSeq` 成立 → 写入。实测：结果区显示
// `RESULT-FOR[$random_int(1,100)]`，表达式框里是 `USER_TYPED_EXPR`
// —— 结果与表达式不属于同一轮，而序号守卫以为它是最新的。
// 判据要对准真正的语义：**推进序号的语句必须出现在写 expr 之前**。
// 第 4 轮第一版我写成"两行不许相邻"，那是错的判据 —— 加一行序号后两行仍
// 相邻，断言照旧失败（而代码是对的）。
// ⚠️ **必须先剥掉行注释**：第 4 轮 M24/M25 两个变异假绿，就是因为注释里
// 为了解释"序号原本只在 onRun() 里 ++resultSeq"而出现了同一个标识符 ——
// `search()` 命中注释（idx 118）早于真代码（idx 402），于是"序号在 expr 之前"
// 恒成立，删掉/挪后代码里的序号都抓不到。同一个坑本轮在 P1-1 已经踩过一次。
const onTryFn = sliceOrFail(fnLib, 'async function onTry(', 'async function onRun(', 'onTry')
  .replace(/^\s*\/\/.*$/gm, '')
const idxSeq = onTryFn.search(/resultSeq\s*\+=|\+\+resultSeq/)
const idxExpr = onTryFn.indexOf('expr.value = snippet')
eq(idxSeq >= 0, true, '前置：onTry 里出现了推进序号的语句')
eq(idxExpr >= 0, true, '前置：onTry 里出现了写表达式')
eq(
  idxSeq >= 0 && idxExpr >= 0 && idxSeq < idxExpr, true,
  '★ 推进序号必须**先于**写 expr —— 否则表达式变了而序号没变，在途响应照样写入（第 4 轮 P1-2）',
)

// ---- 6) N3（第 87 轮审计）：abort 后迟到的 allSettled 结果不能再落地 ----
// Promise.allSettled 要两个都 settle 才返回；validate 往往几十毫秒就 fulfilled，
// 只中和 previewRes 不够 —— 迟到的 validate issues 照样写回 issues/markers。
eq(
  /if \(abort\.signal\.aborted\) \{[\s\S]*?issues\.value = \[\]/.test(runPreview), true,
  '★ 结果落地前必须检查 abort.signal.aborted（否则清空模板后红线回弹）',
)
eq(
  /if \(abort\.signal\.aborted\) \{[\s\S]*?lastMarkers\.value = \[\]/.test(runPreview), true,
  '★ abort 分支要清 lastMarkers（否则重开弹窗又重放旧红线）',
)

// ---- 7) N6-4 / N7-3（第 89 轮审计）：在途标志必须是**计数**，不是 bool ----
// 变异实测：把计数退回 bool，`npm test` 仍全绿 —— 所以必须在这里钉住。
{
  const ex = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
  eq(/const previewInFlight = ref\(0\)/.test(ex), true,
    '★ previewInFlight 是计数（ref(0)），不是 ref(false)')
  eq(/previewInFlight\.value \+= 1/.test(ex), true, '★ 进入预览时计数 +1')
  eq(/previewInFlight\.value = Math\.max\(0, previewInFlight\.value - 1\)/.test(ex), true,
    '★ finally 里计数 -1 且不越界')
  eq(/previewInFlight\.value > 0/.test(ex), true,
    '★ onSave 用 > 0 判断在途（写成真值判断会让 0 也算在途）')
  eq(/previewTimer = null\n\s*runPreview\(\)/.test(ex), true,
    '★ 防抖触发后要把 previewTimer 置 null（否则它永远是"在途"）')
}

// ---- 9) N7-6 / N7-4（第 91 轮审计 N8-5）：这两块行为没有守卫，删掉也全绿 ----
{
  const ex = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
  // N7-6：asset 引用资源不存在 → 补一条 error marker
  eq(/isBinaryFormat\.value && refState\.value === 'ready' && !referencedAsset\.value/.test(ex), true,
    '★ asset 缺资源时必须补红线（真跑 500 invalid_asset_body）')
  eq(/code: 'invalid_asset_body'/.test(ex), true, '★ 那条 marker 的 code 是 invalid_asset_body')
  // N7-4 / N8-4：在途保存的告警必须绑定**保存时的模板文本**
  eq(/const pendingSaveTpl = ref<string \| null>\(null\)/.test(ex), true,
    '★ pendingSaveTpl 存模板文本（bool 会把告警指向错误版本）')
  // N9-4：快照必须在 `await` **之前**取（保存期间还能继续编辑）
  eq(/const savedTplSnapshot = form\.response_body \|\| ''[\s\S]{0,200}await updateExample\(/.test(ex), true,
    '★ 保存前先快照模板文本（await 之后读 form 会拿到未保存的新文本）')
  eq(/pendingSaveTpl\.value = savedTplSnapshot/.test(ex), true,
    '★ onSave 在途时记录的是那个快照，不是实时 form')
  eq(/pendingSaveTpl\.value !== null && pendingSaveTpl\.value === previewedTpl/.test(ex), true,
    '★ 落地时只在模板文本一致时才补告警')
  // 抑制计数必须在 push 之前算（第 90 轮自查）
  eq(/const suppressedCount = markers\.length - visible\.length[\s\S]{0,400}visible\.push\(/.test(ex), true,
    '★ suppressedParseCount 的差值要在 push 之前算')
}

// ---- 8) 报告 ----
if (fails === 0) {
  console.log(`全部通过（preview-abort-wiring：${checks} 条断言）`)
  process.exit(0)
}
console.error(`\n${fails}/${checks} 条失败`)
process.exit(1)
