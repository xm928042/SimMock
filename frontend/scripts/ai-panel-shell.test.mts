/**
 * AiPanelShell 共享壳的**源码形状**断言（规格 §5.4）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/ai-panel-shell.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * 为什么是源码形状而不是渲染断言：仓里没有 jsdom（规格 §9 第 ④ 条），
 * el-dialog 渲不出来。但这次改造真正怕的东西恰好**不是**行为，是**边界归属** ——
 * 「有人又把 A 的 `.db-*` 或 B 的 `.aa-*` 塞回壳里」。纯函数断言钉不住归属
 * （壳里就算多渲染了一段业务，`aiSqlPanel` 的 128 条照样全绿），只能钉源码形状。
 *
 * 覆盖面来自规格 §5.4 三条：① 壳有插槽、业务块不在壳里 ② #footer 可空
 * ③ 壳不引用任何 SQL / template 专属的 api 函数或状态名。
 *
 * ============================ 断言清单（3 组 / 64 条）============================
 *   1) 壳拥有骨架，且不认识任何一方的业务（29）
 *   2) 契约齐全：四插槽 + props/emits + 复用 aiSqlPanel 纯函数（21）
 *   3) 壳不引 SQL / template 专属的状态名（14）
 *
 * 各组条数与下面的 `// ---- ① …（条数）----` 一律对得上，改断言时同步改这两处。
 * 清单与实际条数对不上时，谁也说不清哪套数字是真的 —— 这个文件唯一的职责就废了。
 * ===========================================================================
 */
import { readFileSync } from 'node:fs'

let fails = 0
let checks = 0
function ok(label: string) { checks++; console.log(`✓ ${label}`) }
function bad(label: string, detail = '') { checks++; fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) bad(label, `实际 ${a}\n    期望 ${e}`)
  else ok(label)
}
/** 源码里**有**这段（形状断言的主力） */
function has(hay: string, needle: string, label: string) {
  if (hay.includes(needle)) ok(label)
  else bad(label, `壳里找不到：${JSON.stringify(needle)}`)
}
/** 源码里**没有**这段 —— 「不进壳」的护栏，防止后续把业务块又塞回去 */
function lacks(hay: string, needle: string, label: string) {
  if (!hay.includes(needle)) ok(label)
  else bad(label, `壳里仍然有：${JSON.stringify(needle)}`)
}

const SHELL = 'src/components/common/AiPanelShell.vue'
const shell = readFileSync(new URL(`../${SHELL}`, import.meta.url), 'utf8')

// ============================================================================
// ① 壳拥有骨架，且不认识任何一方的业务
//
// 这组钉的是「共享边界划在壳层」这句话本身。骨架类名是壳的（`aip-*`），
// 业务类名（`.db-*` 是 A 的、`.aa-*` 是 B 的）一个都不许出现在壳里 ——
// 它们要通过插槽交给父组件，在父组件的模板里编译、带父组件的 scope id，
// 所以壳里的 scoped 规则碰不到它们（规格 §5.1）。
// ============================================================================
// ---- ① 壳拥有骨架，且不认识任何一方的业务（29 条）----
has(shell, '.aip-body', '① 左历史列 + 右会话区两栏骨架 .aip-body')
has(shell, '.aip-side', '① 左列 .aip-side')
has(shell, '.aip-main', '① 右列 .aip-main')
has(shell, '.aip-head', '① 顶栏 .aip-head（mode tag + 标题 + 继续编辑）')
has(shell, '.aip-stream', '① 消息流 .aip-stream')
has(shell, '.aip-msg', '① 消息行骨架 .aip-msg')
has(shell, '.aip-msg-role', '① 消息行的「我 / AI」列 .aip-msg-role')
has(shell, '.aip-msg-body', '① 消息行正文容器 .aip-msg-body')
has(shell, '.aip-user-text', '① user 侧（用户原文）留在壳内渲染 .aip-user-text')
// dialog 容器的三个尺寸/行为属性是从 A 逐字搬来的：top=6vh 是为了页脚不被顶出视口
has(shell, 'width="min(900px, 94vw)"', '① 弹窗宽度 min(900px, 94vw)（与 A 同值）')
has(shell, 'top="6vh"', '① 弹窗 top=6vh（页脚不被顶出视口）')
has(shell, 'append-to-body', '① append-to-body')
has(shell, ':close-on-click-modal="false"', '① 点遮罩不关闭（生成中防误触）')
has(shell, 'class="aip-dialog"', '① 弹窗根标记 aip-dialog（不是 op-ai-dialog）')

// ---- 外部类名的 scoped 陷阱（规格 §5.1）：壳自己用到的两处必须自带规则 ----
// 壳模板里的元素带**壳的** data-v，BankOpDialog 的 `.db-hint` / `.cc-err-alert`
// 对它们不再生效 —— 不报错，只是掉样式。所以这两处改名 + 各补一条壳自己的规则。
has(shell, '.aip-hint', '① 提示文字用壳自己的 aip-hint（不是 db-hint）')
has(shell, '.aip-hint {', '① 壳自带 .aip-hint 规则（值照抄 A 的 db-hint）')
has(shell, '.aip-err', '① 流上方错误条用壳自己的 aip-err（不是 cc-err-alert）')
has(shell, '.aip-err {', '① 壳自带 .aip-err 规则（值照抄 A 的 cc-err-alert）')
lacks(shell, 'db-hint', '① 壳里不再有 db-hint（否则掉样式，不报错的那种）')
lacks(shell, 'cc-err-alert', '① 壳里不再有 cc-err-alert（同上）')

// ---- 「不进壳」的护栏：端点 / 旧前缀 / 两侧业务块 ----
lacks(shell, 'sql-assist', '① 壳不引用 /ai/sql-assist 端点（A 专属）')
lacks(shell, 'template-assist', '① 壳不引用 /ai/template-assist 端点（B 专属）')
lacks(shell, 'op-ai-', '① 旧前缀 op-ai- 已清干净（改名成 aip-*，规格 §5.5）')
lacks(shell, 'db-section-title', '① A 的「生成的 SQL」等四个小标题不在壳里（走 #assistant）')
lacks(shell, 'db-var-row', '① A 的捕获建议行不在壳里（走 #assistant）')
lacks(shell, 'aa-', '① B 的任何 .aa-* 块都不在壳里（走 #assistant / #composer）')
lacks(shell, 'body-preview-box', '① 壳不自己摆 SQL/样例预览（那是插槽内容）')
lacks(shell, 'applyCaptureSuggestion', '① 壳不引用 A 的捕获建议处理函数')
// 四个具名插槽齐了才算「契约在」；少一个都说明有人把插槽悄悄删了
eq(
  (shell.match(/<slot\b/g) ?? []).length >= 4, true,
  '① 壳里至少四个具名插槽（assistant / composer / footer / side-actions）',
)

// ============================================================================
// ② 契约齐全：四插槽 + props/emits + 复用 aiSqlPanel 纯函数
//
// 契约本身就是断言对象：任务 1（A 接线）与任务 2（B 接线）都按它写，
// 它一旦少一项，接线那两步就会各写各的兜底 —— 而兜底是静默的。
// ============================================================================
// ---- ② 契约齐全：四插槽 + props/emits + 复用 aiSqlPanel（21 条）----
// needle 带 v-else / v-if 是**故意的**：`<slot v-else name="assistant">` 说明 AI 侧
// 恰好是 user 那一行的 else 分支（两边同时渲染会重影）；`<template v-if
// "$slots.footer" #footer>` 说明不接页脚时连空页脚条都不留。都比「能找到插槽
// 就算过」更紧。
has(shell, 'v-else name="assistant"', '② #assistant 插槽存在，且是 user 那一行的 else 分支')
has(shell, ':msg="m"', '② #assistant 带 :msg 作用域（宿主拿得到当前消息）')
has(shell, ':index="i"', '② #assistant 带 :index 作用域（宿主能算「最后一条」）')
has(shell, 'name="composer"', '② #composer 插槽存在（底部输入区）')
has(shell, 'v-if="$slots.footer" #footer', '② el-dialog 上的 #footer 插槽先判 $slots.footer（B 不接时不留空页脚条）')
has(shell, '<slot name="footer" />', '② #footer 是裸插槽（不带任何必填绑定 → B 不接也不报错）')
has(shell, 'name="side-actions"', '② #side-actions 插槽存在（左列顶部额外入口）')
// 归一化消息的类型由壳定义、宿主引用（规格 §4.3）
has(shell, 'export interface ShellMessage', '② 壳导出 ShellMessage（A/B 归一化成它）')
has(shell, 'role: \'user\' | \'assistant\'', '② ShellMessage.role 是 user/assistant 两态')
// 会话标题与时间**不传函数 prop** —— 纯函数本就在 aiSqlPanel，壳直接复用
has(shell, "from '@/utils/aiSqlPanel'", '② 壳复用 aiSqlPanel（不改它、不重写一遍）')
has(shell, 'convTitle(', '② 历史项标题走 convTitle（不是宿主另写的）')
has(shell, 'formatConvTime(', '② 历史项时间走 formatConvTime（无时区 UTC 陷阱已在纯函数里修）')
has(shell, "v-if=\"mode === 'browse'\"", '② 「继续编辑」只在 browse 态出现')
// props / emits 逐个建全（规格 §3.2 的表）
has(shell, 'withDefaults(', '② props 用 withDefaults 落默认值（宿主可只传一部分）')
has(shell, 'convs?: ConvBriefLike[]', '② convs prop 用 aiSqlPanel 的 ConvBriefLike')
has(shell, 'messages?: ShellMessage[]', '② messages prop 是归一化后的 ShellMessage[]')
has(shell, 'activeTurnCount', '② activeTurnCount prop（左列副标题的「· N 轮」）')
has(shell, "'update:modelValue'", "② emit update:modelValue（v-model 开关）")
has(shell, "'new-conv'", '② emit new-conv（「新开窗口」）')
has(shell, "'select-conv'", '② emit select-conv（点历史项，载荷是会话 id）')
has(shell, "'resume-conv'", '② emit resume-conv（「继续编辑」退出浏览态）')

// ============================================================================
// ③ 壳不引 SQL / template 专属的状态名
//
// 规格 §5.4 第 ③ 条。这组是「壳不认识任何一方」的最后一道：前两组按类名/端点
// 查，这组按**状态名与解析函数**查 —— 有人顺手把 `aiSqlConvId` 抄进来当默认值，
// 类名那组查不出来，这组能查出来。
// ============================================================================
// ---- ③ 壳不引 SQL / template 专属的状态名（14 条）----
lacks(shell, 'aiSqlConvId', '③ 壳不认识 A 的当前会话 id 状态（只认 activeConvId prop）')
lacks(shell, 'aiSqlVisible', '③ 壳不认识 A 的面板可见性状态（只认 modelValue prop）')
lacks(shell, 'aiSqlLoading', '③ 壳不认识 A 的生成中状态（只认 loading prop）')
lacks(shell, 'aiTurns', '③ 壳不认识 A 的轮次数组（只认 messages prop）')
lacks(shell, 'aiConvs', '③ 壳不认识 A 的会话列表状态（只认 convs prop）')
lacks(shell, 'aiFillable', '③ 壳没有「哪一轮可回填」的判据（页脚归宿主）')
lacks(shell, 'conversationId', '③ 壳没有 B 的会话字段名')
lacks(shell, 'sampleVars', '③ 壳不认识 B 的银行变量样例')
lacks(shell, 'parseSqlTurn', '③ 壳不做 A 的消息解析（解析是宿主的事，规格 §3.3）')
lacks(shell, 'parseAssistant', '③ 壳不做 B 的消息解析（同上）')
lacks(shell, 'formatJson', '③ 壳不格式化样例数据（那是 #assistant 里的事）')
lacks(shell, 'aiStatusInfo', '③ 壳没有「AI 未启用」状态（那条 alert 留在 A）')
lacks(shell, 'op_id', '③ 壳不按 op_id 过滤会话（那是 A 的加载条件）')
// 顺带把「A 特有四类不进壳」里剩下两条钉上（另两条已被 ① 的 lacks 覆盖）
lacks(shell, 'op-ai-browse-tip', '③ A 的只读提示条不在壳里（它属于 A 的 #composer）')

if (fails) { console.error(`\nai-panel-shell：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（ai-panel-shell：${checks} 条断言）`)
