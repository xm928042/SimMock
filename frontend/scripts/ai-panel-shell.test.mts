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
 * ④ 是任务 1（A 接壳）的形状护栏，读的是 **BankOpDialog** 而不是壳。
 *
 * ============================ 断言清单（4 组 / 113 条）============================
 *   1) 壳拥有骨架，且不认识任何一方的业务（29）
 *   2) 契约齐全：五插槽 + props/emits + 复用 aiSqlPanel 纯函数（25）
 *   3) 壳不引 SQL / template 专属的状态名（14）
 *   4) A 已用壳、业务块留在 A 的插槽里（45）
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
// ---- ② 契约齐全：四插槽 + props/emits + 复用 aiSqlPanel（23 条）----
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
// #top：横跨两栏的全宽内容，位置在 .aip-body 之上（不在右栏里）。
// 顺序也是断言 —— 它必须排在 .aip-body **前面**，否则就退化成右列窄条了。
has(shell, '<slot name="top" />', '② #top 插槽存在（横跨两栏的全宽内容）')
eq(
  shell.indexOf('<slot name="top" />') < shell.indexOf('<div class="aip-body">'), true,
  '② #top 在 .aip-body 之前（位置就是「两栏之上」，挪到里面就变成右列窄条了）',
)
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
// 「生成完滚到底」这件事的时机归宿主（A 是在响应回来后调的），而滚动容器搬进了壳的
// 模板 —— 壳的 scoped 里没有宿主的 ref。所以壳得把滚法**暴露**出来，否则宿主只能
// 自己去 document.querySelector('.aip-stream')（脆）或干脆不滚（生成完停在顶部）。
has(shell, 'defineExpose', '② 壳 expose 出行内能力（宿主拿得到消息区滚到底）')
has(shell, 'scrollToEnd', '② 壳暴露 scrollToEnd（= 改造前宿主的 scrollAiStreamToEnd）')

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

// ============================================================================
// ④ A（BankOpDialog）已用壳，业务块留在 A 的插槽里
//
// ①~③ 站在壳这边看，④ 站在 A 这边看，钉的是**同一条边界的另一半**：
// 「搬进插槽的东西必须还在 A 里」。规格 §5.1 讲的是为什么它们能留下（插槽内容
// 带父组件的 scope id），这组把「留下」本身钉住 —— 只钉壳的一侧的话，把 A 的
// 某个业务块整段删掉、壳照样全绿。
//
// 其中两条是为**静默失效**准备的（不报错、只是少一行/掉一点样式的那类）：
//   - `loadingHint`：壳把它变成了 prop，忘了传，那行「AI 正在生成…」就**整行消失**，
//     没有报错、没有控制台、测试全绿 —— 用户在等几十秒却什么提示都没有。
//   - 壳的开标签上不许出现 `db-hint` / `cc-err-alert`：壳模板里的元素带壳的
//     data-v，宿主的 scoped 规则碰不到它们（规格 §5.1），写上去只是静默掉样式。
// ============================================================================
const A_PATH = 'src/components/workbench/BankOpDialog.vue'
const a = readFileSync(new URL(`../${A_PATH}`, import.meta.url), 'utf8')
// 壳的开标签（`<ai-panel-shell …>`）：判「宿主类名有没有写回壳的标记上」要按标签切，
// 按整文件搜会误伤插槽里的合法用法（`db-hint` 在 #composer 里就该有）
const aOpenTag = (() => {
  const i = a.indexOf('<ai-panel-shell')
  if (i < 0) return ''
  const j = a.indexOf('>', i)
  return j < 0 ? '' : a.slice(i, j + 1)
})()

// ---- ④ A 已用壳，业务块留在 A 的插槽里（43 条）----
has(a, '<ai-panel-shell', '④ A 的 AI 面板改用共享壳了')
has(a, 'ref="aiShellRef"', '④ A 持有壳的实例（滚到底要走壳 expose 的方法）')
has(a, 'v-model="aiSqlVisible"', '④ 开关接壳的 modelValue（v-model）')
has(a, 'title="AI 生成 SQL"', '④ 弹窗标题接壳的 title')
has(a, ':mode="aiMode"', '④ 四态接壳的 mode（四态判定仍在 A，壳只显示）')
has(a, ':head-title="aiHeadTitle"', '④ 顶栏标题接壳的 headTitle')
has(a, ':empty-hint="aiEmptyHint"', '④ 消息区空态提示接壳的 emptyHint')
has(a, ':history-hint="aiHistoryHint"', '④ 左列提示接壳的 historyHint')
// ↓ 这两条是本组存在的头号理由：文案搬对了，但**忘了传 prop** 就等于删了这行
has(a, 'loading-hint=', '④ 显式传 loadingHint（壳里它是 prop，不传就不渲染这一行）')
has(a, 'AI 正在生成并在本数据源真实试运行', '④ loadingHint 那句文案仍在 A 侧（生成在飞的提示没被吞掉）')
has(a, ':stream-error="aiMsgsError"', '④ 流上方错误条接壳的 streamError')
has(a, ':loading="aiSqlLoading"', '④ 生成在飞接壳的 loading（锁左列与「继续编辑」）')
has(a, ':convs="aiConvs"', '④ 左列会话列表接壳的 convs')
has(a, ':convs-loading="aiConvsLoading"', '④ 左列载入中接壳的 convsLoading')
has(a, ':active-conv-id="aiSqlConvId"', '④ 高亮的会话接壳的 activeConvId')
has(a, ':active-turn-count="aiTurnCount"', '④ 「· N 轮」接壳的 activeTurnCount')
has(a, ':messages="aiShellMessages"', '④ 消息流走壳的 messages（由 aiTurns 归一化而来）')
// 三个事件各接各的编排函数：壳只发信号，不做数据加载（规格 §3.3）
has(a, '@new-conv="onNewAiWindow"', '④ 「新开窗口」→ A 的 onNewAiWindow')
has(a, '@select-conv="openAiConv"', '④ 点历史项 → A 的 openAiConv（默认 browse=true）')
has(a, '@resume-conv="onResumeAiConv"', '④ 「继续编辑」→ A 的 onResumeAiConv')
// 插槽名用简写（`#assistant`），needle 也跟着是简写 —— 判据是「三个插槽都接了」，
// 不是「写的是 long form 还是 short form」
has(a, '#assistant=', '④ 接了 #assistant（消息内部留在 A）')
has(a, '#composer', '④ 接了 #composer（输入区留在 A）')
has(a, '#footer', '④ 接了 #footer（回填动作条留在 A）')
// 「搬进插槽的东西必须还在」—— 这几条就是钉它没被顺手删掉的
has(a, 'db-section-title', '④ 四个小标题（生成的 SQL / 样例数据 / 解释 / 捕获建议）仍在 A')
has(a, 'db-var-list', '④ 捕获建议列表仍在 A（scoped 规则在 A 里，插槽内容带 A 的 scope id）')
has(a, 'db-var-row', '④ 捕获建议单行仍在 A')
has(a, 'applyCaptureSuggestion', '④ 捕获建议的「应用」仍调 A 的合并判据')
has(a, 'aiFillable', '④ 「哪一轮可回填」的判据仍在 A（壳没有这个概念，壳测试 ③ 已钉）')
has(a, 'onBackfillAiSql', '④ 回填 / 回填并试运行仍是 A 的编排')
has(a, 'onAiIntentKeydown', '④ ⌘/Ctrl + Enter 仍在 A（键位判据是 A 的规格）')
has(a, 'onClearAiConversation', '④ 「清空对话」仍在 A 的输入区动作行里')
has(a, 'AI 未启用', '④ 「AI 未启用」提示条还在（搬进 #top 全宽位，文案/类型/类名未改）')
// 「全宽」这件事本身要钉：把提示条塞回 #composer 也算"还在"，但它会被压到右栏宽度 ——
// A 是视觉基准（规格 §6.2），位移即回归。所以按插槽切段，判它不在 #composer 里。
eq(
  (() => {
    // 从 #composer 往后找下一个 `<template #footer>` —— 本文件里还有一个更靠前的
    // `#footer`（BankOpDialog 自己的 el-dialog 页脚），从 0 找会切错段。
    const ci = a.indexOf('<template #composer>')
    const fi = a.indexOf('<template #footer>', ci)
    return ci >= 0 && fi > ci && !a.slice(ci, fi).includes('AI 未启用')
  })(),
  true,
  '④ 「AI 未启用」提示条不在 #composer 里（在 #top 的全宽位，与改造前位置一致）',
)
has(a, '<template #top>', '④ A 接了 #top（全宽内容位）')
has(a, '.db-hint {', '④ 宿主的 .db-hint 规则仍在（#composer 与 #assistant 里到处在用）')
has(a, 'aiShellRef.value?.scrollToEnd()', '④ 滚到底走壳 expose 的方法（容器搬进壳后 ref 不在宿主手上）')
// 壳标记已经不在 A 里
lacks(a, '<div class="op-ai-body"', '④ 壳的骨架标记已从 A 移走（两栏骨架归壳）')
lacks(a, '<aside class="op-ai-side"', '④ 左历史列标记已从 A 移走')
lacks(a, '.op-ai-stream', '④ 消息区（含它的 CSS 规则）已从 A 移走')
// 前缀全清（规格 §5.5 + 门槛 1「没有残留的 op-ai-*」）：留下的那几条按插槽内容
// 改名成 db-ai-*，它们现在归 A 的 scoped 管
lacks(a, 'op-ai-', '④ A 里不再有任何 op-ai-*（搬走的随壳改名，剩下的改成 db-ai-*）')
// 壳自带 MODE_LABEL / MODE_TAG / convTitle+formatConvTime，A 那三份成了死代码
lacks(a, 'AI_MODE_LABEL', '④ A 的四态文案表已删（壳有自己的一份，值同）')
lacks(a, 'aiModeLabel', '④ A 的 aiModeLabel computed 已删（壳的顶栏 tag 自己算）')
lacks(a, 'convMetaOf', '④ A 的 convMetaOf 已删（壳直接调 formatConvTime）')
// scoped 陷阱（规格 §5.1）：壳的开标签上不许出现宿主的类名 —— 写上去只是静默掉样式
eq(aOpenTag.includes('db-hint'), false, '④ 壳的开标签上没有 db-hint（壳的标记不带 A 的 scope id）')
eq(aOpenTag.includes('cc-err-alert'), false, '④ 壳的开标签上没有 cc-err-alert（壳自带 .aip-err）')

if (fails) { console.error(`\nai-panel-shell：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（ai-panel-shell：${checks} 条断言）`)
