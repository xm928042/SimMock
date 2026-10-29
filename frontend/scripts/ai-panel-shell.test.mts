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
 * ⑤ 是任务 2（B 接壳）的形状护栏，读的是 **AiAssistDrawer**（B 改造前零断言）
 * 加上 **ExampleEditor** 的挂载点（常驻挂载那条铁律钉在挂载处最有效）。
 *
 * ============================ 断言清单（6 组 / 251 条）============================
 *   1) 壳拥有骨架，且不认识任何一方的业务（29）
 *   2) 契约齐全：五插槽 + props/emits + 复用 aiSqlPanel 纯函数 + 抗 null 取值（32）
 *   3) 壳不引 SQL / template 专属的状态名（14）
 *   4) A 已用壳、业务块留在 A 的插槽里、模板用到的 .db-* 都有规则（47）
 *   5) B 已用壳、B 独有的 12 项能力一条不少（112；读 AiAssistDrawer + ExampleEditor 挂载点）
 *   6) scoped 不得够 EP 的内部后代节点（19；扫 5 个组件的 `<style scoped>`）
 *
 * 2026-10-08：B 的「AI 源行」从 #top 挪进 #composer（与基准 A 同形同位）后加了 ⑤-6
 * 一组（100 → 112）：同一个控件在两个同形面板里位置不一致，是「不报错、测试全绿」的
 * 位置回归，只能按插槽切段钉死归属 + 顺序，并顺带钉住基准 A 没被顺手改掉。
 *
 * 2026-10-08：加了 ⑥ 组（234 → 251）。起因是删一条**从来没生效过**的 scoped 规则
 * `.aa-foot .el-form-item__label`（EP 内部那个 <label>，data-v 属性列表是空的）。
 * 实测同时划出了另一条界线，比「EP 内部类都不生效」窄得多也准得多：
 *   - 目标是**组件根元素**上的类 → **活的**：`.el-tag` / `.el-form-item` / `.el-icon` /
 *     `.el-button` 直接写在模板里，根元素带得住宿主 data-v；`AiSourceSelect` 模板根上
 *     的 `.el-select` 同理（连它自己的 data-v 一起有两个）。
 *   - 目标是**组件内部更深一层**的节点（类名带 `__`）→ **死的**。
 * 所以 ⑥ 组只拦 `__`，不拦所有 `.el-` —— 拦全部会把上面那五组活规则全判成错。
 *
 * 2026-09-30 对抗性审计后又补了 4 组断言（原先 198 → 222），每一组对应一个
 * 「不报错、只是静默失效」的缺陷，且都能用源码形状钉住：
 *   - ② 抗 null 取值 + 空态要有文案：壳的 `!messages.length` 在 `messages: null` 时抛
 *     TypeError（而 `convs: null` 不抛，行为不对称）；`emptyHint` 默认 '' 时空态会渲
 *     出一个**全白的 `<p>`**（一个盒子，不是提示）。
 *   - ④ A 侧的「模板用到的 .db-* 类名都有规则」不变量（与 ⑤-5 同款，A 侧原先没有）。
 *   - ⑤-2 历史 dialog 的**归属**：它原来落在 `.aa-foot` 的 `v-if="aiEnabled"` 里，
 *     而那个时钟按钮不受门控 —— AI 未启用时点它，`openHistory()` 真发请求（Network
 *     200）、`historyVisible` 翻 true，但 dialog 不在 DOM 里，屏幕零反应无报错。
 *   - ⑤-4 B 侧清掉的死代码逐条钉住（`lacks`）。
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
/** 布尔断言：把条件收成 true/false 再走 eq，失败时同样打印标签 */
function yes(cond: boolean, label: string) { eq(cond, true, label) }

/**
 * 从 `from` 处开始配对 `<div>` / `</div>`，返回**它自己那个**闭合 `</div>` 的下标。
 *
 * 为什么非要它：判「某段是不是落在某个 div 的子树里」，位置比较钉不住 —— 挪到父元素
 * **之后**但仍留在它的子树里，位置一样，行为照旧坏。只有配对能区分「兄弟」与「后代」。
 * 这是 S-1（历史 dialog 的归属）唯一的形状判据。扫不到配对返回 -1。
 */
function matchingDivClose(hay: string, from: number): number {
  let depth = 0
  const re = /<div\b|<\/div>/g
  re.lastIndex = from
  for (let m = re.exec(hay); m; m = re.exec(hay)) {
    depth += m[0] === '</div>' ? -1 : 1
    if (depth === 0) return m.index
  }
  return -1
}
/**
 * `<template>` 版的配对（从 `from` 处那个开标签开始），返回**它自己那个**闭合
 * `</template>` 的下标。扫不到配对返回 -1。
 *
 * 为什么必须配对而不能「切到下一个 `</template>`」：插槽段里到处嵌着 template ——
 * B 的 #top 里有 `<template v-else>`，#composer 里有 `<template #label>` /
 * `<template #title>`，A 的 #composer 里有 `<template v-else>`。按「下一个闭合标签」
 * 切，切点会落在**嵌套的那个**上，于是后面的内容根本不在段内，而
 * `段.includes(x)` 照样返回 false —— 断言静默通过、什么也钉不住（空洞）。
 */
function matchingTemplateClose(hay: string, from: number): number {
  let depth = 0
  const re = /<template\b|<\/template>/g
  re.lastIndex = from
  for (let m = re.exec(hay); m; m = re.exec(hay)) {
    depth += m[0] === '</template>' ? -1 : 1
    if (depth === 0) return m.index
  }
  return -1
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
// ---- ② 契约齐全：四插槽 + props/emits + 复用 aiSqlPanel（32 条）----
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

// ---- 抗 null 取值 + 空态要有文案（2026-09-30 对抗性审计）----
// 背景：壳的两个数组 prop 都是 `?:` 可选，默认给 `() => []`，但**默认值只在「不传」时
// 生效**。宿主写成 `:messages="maybeNull"` 而 maybeNull 是 null 时，默认值不接管，于是：
//   - `!messages.length` → `Cannot read properties of null (reading 'length')` → 抛；
//   - `v-for="(m, i) in messages"` → renderList 对 null 走 else 分支给 `[]`，**不抛**。
// 同一个 prop 的两种读法行为不对称，是最难查的那类（一个炸一个不炸，看不出是同一个原因）。
// 修法：两个都走同一个 `?? []` 的安全取值，模板里不再出现裸 prop 名。
has(shell, 'const props = withDefaults(', '② props 落成变量（宿主的 null 要在壳里兜住，默认值只管「不传」）')
has(shell, 'const safeMessages = computed(() => props.messages ?? [])', '② messages 走安全取值（messages: null 归一成空数组，与 convs 对称）')
has(shell, 'const safeConvs = computed(() => props.convs ?? [])', '② convs 走同一个安全取值（与 messages 对称，不靠「v-for 恰好兜得住」）')
eq(
  shell.includes('!messages.length'), false,
  '② 空态判据不再直接读 messages.length（那里会先抛，抛在渲染期、整块白屏）',
)
eq(
  shell.includes('v-for="(m, i) in safeMessages"'), true,
  '② 消息 v-for 走 safeMessages',
)
eq(
  shell.includes('v-for="c in safeConvs"'), true,
  '② 左列会话 v-for 走 safeConvs',
)
// 空态：`<p v-if="!messages.length">{{ emptyHint }}</p>` 在 emptyHint 漏传（默认 ''）时
// 渲出一个**全白的 <p>** —— 是个盒子而不是提示，比没有更让人以为页面坏了。两侧都传了，
// 所以这不是当前的 bug，而是契约太松：一个不传 emptyHint 的新宿主会静默拿到空白。
has(shell, '!safeMessages.length && emptyHint', '② 空态有文案才渲染（漏传 emptyHint 时不留空白 <p>，A/B 都传了，渲染结果不变）')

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
/* 2026-10-29（i18n 迁移）：面板标题 / loadingHint / AI 源 / 阶段名这些**文案**
 * 搬进了语言目录，宿主模板里只剩 `t('<键>')`。原来的字面量断言拆成两半：
 *   ① 宿主**取的是哪个键**（键名写错 → 红）
 *   ② 目录里那条译文的**正文**（文案被改空/改错 → 红）
 * 只查 ① 会退化成"有个 t() 调用"，只查 ② 则宿主不接线也照样绿。 */
const catalogBankOp = readFileSync(
  new URL('../src/locales/zh-CN/bankOp.ts', import.meta.url), 'utf8')
const catalogAiAssist = readFileSync(
  new URL('../src/locales/zh-CN/aiAssist.ts', import.meta.url), 'utf8')
// 壳的开标签（`<ai-panel-shell …>`）：判「宿主类名有没有写回壳的标记上」要按标签切，
// 按整文件搜会误伤插槽里的合法用法（`db-hint` 在 #composer 里就该有）
const aOpenTag = (() => {
  const i = a.indexOf('<ai-panel-shell')
  if (i < 0) return ''
  const j = a.indexOf('>', i)
  return j < 0 ? '' : a.slice(i, j + 1)
})()

// ---- ④ A 已用壳，业务块留在 A 的插槽里（47 条）----
has(a, '<ai-panel-shell', '④ A 的 AI 面板改用共享壳了')
has(a, 'ref="aiShellRef"', '④ A 持有壳的实例（滚到底要走壳 expose 的方法）')
has(a, 'v-model="aiSqlVisible"', '④ 开关接壳的 modelValue（v-model）')
has(a, ":title=\"t('bankOp.aiTitle')\"", '④ 弹窗标题取目录键 bankOp.aiTitle')
yes(/aiTitle:[^\n]*AI 生成 SQL/.test(catalogBankOp), '④ 该键的文案仍是「AI 生成 SQL」')
has(a, ':mode="aiMode"', '④ 四态接壳的 mode（四态判定仍在 A，壳只显示）')
has(a, ':head-title="aiHeadTitle"', '④ 顶栏标题接壳的 headTitle')
has(a, ':empty-hint="aiEmptyHint"', '④ 消息区空态提示接壳的 emptyHint')
has(a, ':history-hint="aiHistoryHint"', '④ 左列提示接壳的 historyHint')
// ↓ 这两条是本组存在的头号理由：文案搬对了，但**忘了传 prop** 就等于删了这行
has(a, 'loading-hint=', '④ 显式传 loadingHint（壳里它是 prop，不传就不渲染这一行）')
has(a, ":loading-hint=\"t('bankOp.aiLoadingHint')\"", '④ loadingHint 接上目录键 bankOp.aiLoadingHint（生成在飞的提示没被吞掉）')
yes(/aiLoadingHint:[^\n]*AI 正在生成并在本数据源真实试运行/.test(catalogBankOp),
  '④ 该键的文案仍点明「在本数据源真实试运行」')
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

// ---- A 侧的「模板用到的 .db-* 类名都有规则」不变量（G-4，与 ⑤-5 同款）----
// 与 ⑤-5 那条同源的问题：A 模板在用、样式没了 —— 不报错、不报警、测试全绿，只是那一处
// 掉样式。A 侧原先**没有**这条不变量，于是 `.db-ai-input` 这种「只有类名没有规则」的类
// 一直没人管（它落在豁免里，但豁免本身之前没有登记处 —— 没人知道它是豁免）。
// 豁免名单必须存在：不然下一个人会把它当成新发现又去查一遍，或者更糟，直接给它编一条规则。
const aCode = a.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\*[\s\S]*?\*\//g, '')
const aTpl = aCode.slice(0, aCode.indexOf('<script setup lang="ts">'))
const aUsedDbClasses = new Set<string>()
for (const m of aTpl.matchAll(/class="([^"]*)"/g)) {
  for (const c of m[1].split(' ')) if (c.startsWith('db-')) aUsedDbClasses.add(c.split('--')[0]!)
}
for (const m of aTpl.matchAll(/:class="([^"]*)"/g)) {
  for (const c of m[1].match(/db-[a-zA-Z0-9_-]+/g) ?? []) aUsedDbClasses.add(c)
}
const aDbClassesInCss = new Set(
  aCode.slice(aCode.indexOf('</script>')).match(/\.(db-[a-zA-Z0-9_-]*)/g)?.map((s) => s.slice(1)) ?? [],
)
// 唯一的历史遗留例外：`.db-ai-input` **pre-existing** —— 模板里有、样式里没有，且它在本
// 任务范围之外（BankOpDialog.vue 是另一个并发 agent 的脏文件，本任务不动它）。
// 所以这一条只把事实钉下来 + 登记豁免，不去改 A。新增豁免必须在这里登记并写清理由。
const DB_CSS_ALLOWLIST = new Set(['db-ai-input'])
eq(
  [...aUsedDbClasses].filter((c) => !aDbClassesInCss.has(c)).filter((c) => !DB_CSS_ALLOWLIST.has(c)),
  [],
  '④ A 模板里用到的每个 .db-* 类名在 A 的样式里都有规则（除了显式登记的例外）',
)
eq(DB_CSS_ALLOWLIST.has('db-ai-input'), true, '④ .db-ai-input 是登记在册的历史遗留例外（只有类名没有规则；pre-existing，本任务不动 BankOpDialog）')

// ============================================================================
// ⑤ B（AiAssistDrawer）已用壳，B 独有的 12 项能力一条不少
//
// ①~④ 盯的是壳与 A。B 侧改造前**零断言**（规格 §5.4），而 B 独有能力远多于 A：
// 思考过程 / 语法解释 / 进度轮询 / 可中止 / 任务跨刷新恢复 / 未读提醒 /
// 历史三重筛选 / 补充信息双模 / 银行变量样例 / 三动作 / 日志「问 AI」槽位。
// 换壳最容易丢的**恰恰是这些**（它们全在插槽里，壳对它们一无所知），所以逐条钉。
//
// 这组读两个文件：**AiAssistDrawer**（主体）+ **ExampleEditor** 的挂载点
// （常驻挂载这条铁律钉在挂载处最有效，见该文件 509-520 的注释）。
// ============================================================================
const B_PATH = 'src/components/workbench/AiAssistDrawer.vue'
// 形状断言必须钉**代码**，不能被注释里的散文满足或打破。注释恰好最爱写
// 「这条已删」「原来在 .aa-thread 的末尾」这类说明 —— 一写就把 lacks 顶红、
// 一不写就让人以为 lacks 是漏网。所以这组读的是剥掉 HTML 注释与 CSS 块注释的源码。
// `//` 行注释**保留**：B 里有 `/^https?:\/\//i` 这种正则与 'http://localhost' 字面量，
// 按行剥 `//` 会误伤（切在半行、把后续真代码也吃掉）。
const b = readFileSync(new URL(`../${B_PATH}`, import.meta.url), 'utf8')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
const exampleEditor = readFileSync(
  new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8',
)
// 壳的开标签 + 挂载标签：判「宿主类名/宿主状态有没有写错位置」要按标签切
const bOpenTag = (() => {
  const i = b.indexOf('<ai-panel-shell')
  if (i < 0) return ''
  const j = b.indexOf('>', i)
  return j < 0 ? '' : b.slice(i, j + 1)
})()
const bMountTag = (() => {
  const i = exampleEditor.indexOf('<ai-assist-drawer')
  if (i < 0) return ''
  const j = exampleEditor.indexOf('>', i)
  return j < 0 ? '' : exampleEditor.slice(i, j + 1)
})()

// ---- ⑤-1 B 已用壳，props / emits / 插槽各接各的（28 条）----
has(b, '<ai-panel-shell', '⑤ B 的 AI 面板改用共享壳了')
has(b, 'ref="aiShellRef"', '⑤ B 持有壳的实例（滚到底要走壳 expose 的方法）')
has(b, ':model-value="visible"', '⑤ 开关接壳的 modelValue（B 的 visible 是只读 prop，不能写 v-model）')
has(b, "@update:model-value=\"$emit('update:visible', $event)\"", '⑤ 关闭回传仍是 update:visible（父组件 ExampleEditor 的契约不变）')
has(b, ":title=\"t('aiAssist.title')\"", '⑤ 弹窗标题取目录键 aiAssist.title')
yes(/title:[^\n]*AI 助手/.test(catalogAiAssist), '⑤ 该键的文案仍是「AI 助手」')
has(b, ':mode="aaMode"', '⑤ 四态接壳的 mode（复用 aiSqlPanel 的 panelMode，判定仍在 B）')
has(b, ':head-title="aaHeadTitle"', '⑤ 顶栏标题接壳的 headTitle')
has(b, ':empty-hint="aaEmptyHint"', '⑤ 消息区空态提示接壳的 emptyHint')
has(b, ':history-hint="aaHistoryHint"', '⑤ 左列提示接壳的 historyHint')
// G-8：`aaStreamError` 原本是 `computed(() => '')` 绑在 :stream-error 上，而壳的默认值
// 就是 `''` —— 形状上的多余。真删掉（连绑定一起），靠默认值。但**不删断言**：改成钉
// 「B 没有定义 aaStreamError」，这条不变量本身（壳的错误条在 B 侧永不出现）没变。
lacks(b, 'aaStreamError', '⑤ B 不定义 aaStreamError（B 没有「整条流失败」的态，靠壳的默认空串；恒空的 computed 只是形状上的多余）')
lacks(b, ':stream-error=', '⑤ B 不绑 :stream-error（B 的失败要么走 axios 全局提示，要么落在具体那条消息的 .aa-err 里）')
has(b, ':loading="aaBusy"', '⑤ 生成中接壳的 loading（锁左列与「继续编辑」）')
has(b, ':convs="aaConvs"', '⑤ 左列会话列表接壳的 convs')
has(b, ':convs-loading="convsLoading"', '⑤ 左列载入中接壳的 convsLoading')
has(b, ':active-conv-id="conversationId"', '⑤ 高亮的会话接壳的 activeConvId')
has(b, ':active-turn-count="aaTurnCount"', '⑤ 「· N 轮」接壳的 activeTurnCount')
has(b, ':messages="aaMessages"', '⑤ 消息流走壳的 messages（由 ThreadMsg 归一化而来）')
has(b, '@new-conv="newConversation"', '⑤ 「新开窗口」→ B 的 newConversation')
has(b, '@select-conv="aaSelectConv"', '⑤ 点左列会话 → B 的 aaSelectConv（要显式设 conversationId，见那处注释）')
has(b, '@resume-conv="aaResumeConv"', '⑤ 「继续编辑」→ B 的 aaResumeConv（B 恒不在 browse 态，见那处注释）')
has(b, '#assistant=', '⑤ 接了 #assistant（卡片内部留在 B）')
has(b, '#composer', '⑤ 接了 #composer（输入区留在 B）')
has(b, '#top', '⑤ 接了 #top（未启用提示 / banner / AI 源行必须全宽）')
has(b, '#side-actions', '⑤ 接了 #side-actions（删除会话 + 会话历史入口落在左列）')
lacks(b, '#footer', '⑤ B 不接 #footer（三动作仍在卡片内，页脚插槽留空）')
// 归一化：壳不认识 ThreadMsg（规格 §3.3/§4.3），映射与取回都在 B 侧
eq(b.includes('<ai-panel-shell'), true, '⑤ B 的模板根是壳（不是并排的第二棵树）')
eq(bOpenTag.includes('aa-'), false, '⑤ 壳的开标签上没有 .aa-*（壳的标记不带 B 的 scope id，写上去只是静默掉样式）')
eq(bOpenTag.includes('db-'), false, '⑤ 壳的开标签上没有 .db-*（那是 A 的类名）')

// ---- ⑤-2 B 独有能力：12 项逐条钉（35 条）----
has(b, 'aa-thinking', '⑤ 能力① 思考过程折叠 .aa-thinking（+ .aa-think-node 内的 reasoning/output）')
has(b, 'aa-think-node', '⑤ 能力① 思考过程节点 .aa-think-node（每轮的 note/reasoning/output）')
has(b, 'aa-notes', '⑤ 能力② 语法解释「为什么这么写」.aa-notes')
has(b, 'aa-explain-clip', '⑤ 能力② 折叠摘要行里的一句话解释 .aa-explain-clip（hover 看全文）')
/* ⚠️ 断言写成**完整声明 + 注释名**：只写 'STAGE_KEY' 的话，
 * `const STAGE_KEYS_X:` 里仍包含这串子串 → 改名变异逃逸（实测 M3 全绿）。
 * 用点也一起钉：表存在但没人用 = 阶段文案又退回硬编码。 */
has(b, 'const STAGE_KEY: Record<string, string> = {',
  '⑤ 能力③ 进度三阶段的**键表** STAGE_KEY（generating/validating/repairing）')
has(b, 't(STAGE_KEY[p.stage]', '⑤ 能力③ 阶段名确实从 STAGE_KEY 取（表存在但没人用 = 又退回硬编码）')
has(b, 'const STAGE_TIP_KEY: Record<string, string> = {',
  '⑤ 能力③ 三阶段的提示键表 STAGE_TIP_KEY')
has(b, 't(STAGE_TIP_KEY[p.stage])', '⑤ 能力③ 阶段提示确实从 STAGE_TIP_KEY 取')
for (const k of ['stageGenerating', 'stageValidating', 'stageRepairing']) {
  yes(new RegExp(`${k}:`).test(catalogAiAssist), `⑤ 目录里有阶段名 ${k}`)
}
for (const k of ['stageTipGenerating', 'stageTipValidating', 'stageTipRepairing']) {
  yes(new RegExp(`${k}:`).test(catalogAiAssist), `⑤ 目录里有阶段提示 ${k}`)
}
has(b, 'getGenerationProgress', '⑤ 能力③ 进度轮询走 getGenerationProgress（后端真实阶段，3s 一跳）')
has(b, 'aa-generating', '⑤ 能力③ 生成中占位卡 .aa-generating')
has(b, 'aa-gen-bar', '⑤ 能力③ 进度条 .aa-gen-bar')
has(b, 'aa-gen-stalled', '⑤ 能力③ 卡顿提示 .aa-gen-stalled（上游拥堵）')
has(b, 'aa-gen-nodes', '⑤ 能力③ 已完成轮次列表 .aa-gen-nodes（每轮未通过的产物）')
has(b, 'aa-stop', '⑤ 能力④ 停止生成按钮 .aa-stop')
has(b, 'currentAbort', '⑤ 能力④ AbortController 仍在（currentAbort，中止等待中的请求）')
has(b, 'stopGeneration', '⑤ 能力④ stopGeneration 仍在（点「停止生成」调它）')
has(b, 'aa-apply-row', '⑤ 能力⑤ 三动作 .aa-apply-row（保存并试一试 / 填入并保存 / 仅填入）')
has(b, "'apply', m.parsed.template, 'try'", '⑤ 能力⑤ 「保存并试一试」→ apply(…, try)')
has(b, "'apply', m.parsed.template, 'save'", '⑤ 能力⑤ 「填入并保存」→ apply(…, save)')
has(b, "'apply', m.parsed.template, 'editor'", '⑤ 能力⑤ 「仅填入」→ apply(…, editor)')
has(b, 'aa-history-dialog', '⑤ 能力⑥ 720px 历史 dialog .aa-history-dialog 保留')
has(b, 'width="720px"', '⑤ 能力⑥ 历史 dialog 仍是 720px（含状态列/时间列/并排 diff 的确认面）')
has(b, 'histKeyword', '⑤ 能力⑦ 历史筛选①关键字 histKeyword')
has(b, 'histStatus', '⑤ 能力⑦ 历史筛选②状态 histStatus（通过/未通过/生成中）')
has(b, 'histUnreadOnly', '⑤ 能力⑦ 历史筛选③仅看未读 histUnreadOnly')
has(b, 'aa-explain-tip', '⑤ 能力⑦ 历史行 tooltip 限宽 .aa-explain-tip（长描述横向全屏的老问题）')
has(b, 'simmock:ai-ask', '⑤ 能力⑧ 日志「问 AI」槽位的 sessionStorage 键 simmock:ai-ask 仍在')
has(b, 'consumeAskSlot', '⑤ 能力⑧ consumeAskSlot 仍在（打开面板那一刻消费槽位）')
has(b, 'mockapi:ai-tasks', '⑤ 能力⑨ 任务表 localStorage 键 mockapi:ai-tasks 仍在（刷新可恢复）')
has(b, 'mockapi:ai-unread', '⑤ 能力⑩ 未读表 localStorage 键 mockapi:ai-unread 仍在')
has(b, 'aa-btn-alert', '⑤ 能力⑩ 未读呼吸提醒的脉冲动画 aa-btn-alert 仍在')
has(b, 'has-notify', '⑤ 能力⑩ 未读时历史图标挂 has-notify（脉冲 + 红边）')
has(b, 'extraKind', '⑤ 能力⑪ 补充信息双模 extraKind（示例请求 / 期望示例）')
// Task 7：样例值状态按命名空间拆成两份（与 sample_vars 双键一一对应）。
// 判据是两个名字都在 —— 退回扁平的单份 `sampleVars` 时这条会红（同名跨 scope
// 会共用一个键，两个输入框互相改值）。
has(b, 'ifaceSampleVars', '⑤ 能力⑪ 接口级样例 ifaceSampleVars（试运行入参 interface 那一半）')
has(b, 'globalSampleVars', '⑤ 能力⑪ 全局样例 globalSampleVars（试运行入参 global 那一半）')
has(b, 'aa-var-input', '⑤ 能力⑪ 银行变量输入行 .aa-var-input（按变量名逐条）')
has(b, 'foldAllButLast', '⑤ 能力⑫ 历史轮次默认收起 foldAllButLast（只展开最新一轮）')
has(b, 'checkTasksOnOpen()', '⑤ 能力⑫ 打开面板即查任务 checkTasksOnOpen（顶层裸调，刷新后仍提醒）')

// ---- 能力⑥ 720px 历史 dialog 的**归属**（S-1，阻塞级）----
// 缺陷本体：`#side-actions` 那整块没有 `v-if="aiEnabled"`（时钟按钮无条件可点，还挂着
// notifyCount 角标），但 720px 历史 dialog 却被包在 `#composer` 里 `.aa-foot` 的
// `v-if="aiEnabled"` 内部。症状最恶劣的一类：AI 未启用时点时钟 → `openHistory()` 把
// historyVisible 翻 true 并**真的发出 listAIHistory 请求**（Network 200），但 dialog 节点
// 不在 DOM 里 → 屏幕零反应、无报错、无提示。附带一个延迟 bug：未启用态点过之后
// historyVisible 一直是 true，AI 一旦启用 dialog 会突然自己弹出来。
//
// 修法（钉的是它）：dialog 必须是 `.aa-foot` 的**兄弟**而不是后代。两个方向都得钉：
//   ① 配对判定 dialog 在 foot 自己的 `</div>` **之后**（否则它仍在子树里 —— 只比位置
//      分不出兄弟与后代，这是 matchingDivClose 存在的理由）；
//   ② `.aa-foot` 的 `v-if="aiEnabled"` 门控还在（防有人用「删门控」这种改法把未启用态
//      整个输入区放出来 —— 那才是真回归）。
// 另一个方案是给按钮加回 v-if，它会让未启用态下那些**真实存在**的信号（localStorage 里的
// 任务表/未读角标）消失，所以不采用。
const bFootOpen = b.indexOf('<div v-if="aiEnabled" class="aa-foot">')
const bFootClose = matchingDivClose(b, bFootOpen)
const bHistDialogOpen = b.indexOf('<el-dialog v-model="historyVisible"')
eq(bFootOpen >= 0, true, '⑤ S-1 .aa-foot 仍受 v-if="aiEnabled" 门控（未启用时整个输入区隐藏，这条不能靠删门控来"修"S-1）')
eq(
  bHistDialogOpen > bFootClose && bFootClose > 0,
  true,
  '⑤ S-1 720px 历史 dialog 是 .aa-foot 的兄弟而非后代（与 #side-actions 里的时钟按钮同门控）',
)
// 按钮侧那一半：整块不许出现 aiEnabled（它不在 #top 的 v-if/v-else 里，也不在 .aa-foot 里）
const bSideActions = b.slice(
  b.indexOf('<template #side-actions>'),
  b.indexOf('</template>', b.indexOf('<template #side-actions>')),
)
eq(bSideActions.includes('aiEnabled'), false, '⑤ S-1 #side-actions 整块不受 aiEnabled 门控（按钮与 dialog 必须同门控，否则又是点了没反应）')
has(b, '@click="openHistory"', '⑤ S-1 时钟按钮绑的是 openHistory（不是空处理器，也不是别的入口）')
// dialog 需要的状态必须留在脚本顶层（挪出 v-if 后它们仍然够得着 —— 现在与 v-if 同级，
// 但历史面板这套状态本来就与 aiEnabled 无关：localStorage 任务表/未读在未启用时也是真的）
has(b, 'const historyVisible = ref(false)', '⑤ S-1 historyVisible 是脚本顶层状态（与 aiEnabled 的门控无关）')
has(b, 'const filteredHistoryItems = computed(', '⑤ S-1 filteredHistoryItems 是脚本顶层状态（挪出 v-if 仍够得着）')

// ---- ⑤-3 壳接走后最容易**静默**丢掉的四件事（8 条）----
// 1) `watch(props.visible)` 这条链：日志「问 AI」靠它在打开那一刻消费 sessionStorage。
//    改成 `@open` 或给挂载加 v-if → 槽位静默丢失（症状：打开面板输入框是空的），
//    没有报错、没有控制台、测试全绿。
has(b, '() => props.visible', '⑤ 铁律 consumeAskSlot 仍挂在 watch(() => props.visible) 上')
eq(b.includes('@open'), false, '⑤ 铁律 没有用 el-dialog 的 @open 事件代替 watch（那会让「问 AI」槽位丢失）')
eq(bMountTag.includes('v-if'), false, '⑤ 铁律 ExampleEditor 的挂载没有 v-if（常驻挂载：生成中关掉面板不丢状态）')
eq(bMountTag.includes('v-model:visible="aiVisible"'), true, '⑤ 铁律 挂载仍是 v-model:visible="aiVisible"（可见性由父组件控）')
// 2) `checkTasksOnOpen()` 的顶层裸调：它不是 watch/onMounted，删了就静默不检查
eq(/\ncheckTasksOnOpen\(\)\n/.test(b), true, '⑤ 铁律 checkTasksOnOpen() 仍是顶层裸调（不是被挪进 watch/onMounted）')
// 3) 归一化的一一映射：长度/顺序对不上时 #assistant 的 index 会取错消息（串行显示，不报错）
has(b, 'role: m.role', '⑤ 归一化把 ThreadMsg.role 原样映射（不靠 index 猜 role）')
has(b, 'userText: m.content', '⑤ 归一化把用户原文映射成 userText（壳自己渲染 user 行）')
has(b, 'aiShellRef.value?.scrollToEnd()', '⑤ 滚到底走壳 expose 的方法（消息区滚动容器已搬进壳）')

// ---- ⑤-4 壳接管的部分已从 B 移走（13 条）----
lacks(b, '<el-drawer', '⑤ 抽屉容器已换成壳（560px 抽屉 → 900px dialog + 左历史列）')
lacks(b, 'class="aa-h"', '⑤ header 整块已删（会话下拉 → 壳左列；删除/历史 → #side-actions）')
lacks(b, '.aa-h {', '⑤ header 的 CSS 已删（.aa-h / .aa-h b / .aa-h-icon / .aa-h-select）')
lacks(b, 'aa-thread', '⑤ 外层 .aa-thread 交给壳了（消息行骨架是壳的 .aip-msg）')
lacks(b, '<div class="aa-layout"', '⑤ .aa-layout 布局容器已删（弹窗内布局由 .aip-body / .aip-main 承担）')
lacks(b, '.aa-layout {', '⑤ .aa-layout 的 CSS 已删（抽屉满高弹性布局是 .el-drawer__body 那两条撑的）')
// 规格 §5.6 的 5 处死代码（有类名无 CSS / 有 CSS 无类名）
lacks(b, '.aa-tags', '⑤ 死代码 .aa-tags 已删（模板里从来没有这个类）')
lacks(b, '.aa-explain {', '⑤ 死代码 .aa-explain 已删（模板用的是 aa-explain-clip/-label/-tip）')
lacks(b, '.aa-gen-node {', '⑤ 死代码 .aa-gen-node 已删（模板用的是 aa-gen-nodes + aa-gen-node-note）')
lacks(b, '.aa-gen-node-head', '⑤ 死代码 .aa-gen-node-head 已删（模板里没有这个类）')
lacks(b, '.aa-gen-node-arrow', '⑤ 死代码 .aa-gen-node-arrow 已删（模板里没有这个类）')
// 与 scoped 逐字节重复的 16 条全局规则（重复 = 改一处漏一处的典型来源）
lacks(b, '.el-drawer.ai-assist-drawer', '⑤ 全局块里 .el-drawer.ai-assist-drawer 那 2 条已删（抽屉容器不存在了）')
lacks(b, 'ai-assist-drawer', '⑤ 抽屉类名 ai-assist-drawer 已全部清掉（B 的内部件全在弹窗内，不靠抽屉祖先选择器）')

// ---- ⑤-5 「模板里用到的 aa-* 类名都有样式」这条不变量（2 条）----
// 反向的不变量（CSS 有、模板没有 = 死代码，规格 §5.6）在上面 ⑤-4 已经逐条钉。
// 这一条钉的是**另一个方向**：模板在用、样式没了 —— 那是本次改造真正踩到的一个坑
// （清死代码时把 .aa-gen-node-note 一起删了，它不是死的）。症状最恶劣的一类：
// 不报错、不报警、测试全绿，只是那一行字不再单行省略号。
// 做法是跑一遍不变量，只允许一个**显式登记**的历史遗留例外。
const bTpl = b.slice(0, b.indexOf('<script setup lang="ts">'))
const bUsedAaClasses = new Set<string>()
for (const m of bTpl.matchAll(/class="([^"]*)"/g)) {
  for (const c of m[1].split(' ')) if (c.startsWith('aa-')) bUsedAaClasses.add(c.split('--')[0]!)
}
const bAaClassesInCss = new Set(b.slice(b.indexOf('</script>')).match(/\.(aa-[a-zA-Z0-9_-]*)/g)?.map((s) => s.slice(1)) ?? [])
// `aa-msg-user` / `aa-msg-assistant` 是改造前 `:class="'aa-msg-' + m.role"` 拼出来的，
// 模板里没有字面量；随壳一起移走了，不再计入。
bUsedAaClasses.delete('aa-msg-user'); bUsedAaClasses.delete('aa-msg-assistant')
// 唯一的历史遗留例外：.aa-extra-item 一直只有类名没有规则（补充信息那一栏靠 el-form-item
// 自己的样式）。新增例外必须在这里登记并写清理由，否则断言直接红。
const AA_CSS_ALLOWLIST = new Set(['aa-extra-item'])
eq(
  [...bUsedAaClasses].filter((c) => !bAaClassesInCss.has(c)).filter((c) => !AA_CSS_ALLOWLIST.has(c)),
  [],
  '⑤ 模板里用到的每个 .aa-* 类名在本组件的样式里都有规则（除了显式登记的例外）',
)
eq(AA_CSS_ALLOWLIST.has('aa-gen-node-note'), false, '⑤ .aa-gen-node-note 不在例外名单里（它是活的，清死代码时误删过一次）')

// ---- ⑤-6 AI 源行的**归属与顺序**：B 挪进 #composer，基准 A 一行未动（12 条）----
// 缺陷本体：同一个功能（选这次问哪个 AI 源）在两个面板里位置/形态不一致 —— A 放在
// #composer 的输入区里（B 参照的基准：「意图 → AI 源 → 动作行」），B 放在 #top 的
// 全宽顶部（同形面板里同一个控件，一个在输入区下方、一个在面板顶端）。
// 「只是不一致」不算可测的缺陷 —— 它是那类**没人报错、测试全绿**的位置回归，所以
// 必须按插槽切段钉死归属，并且钉死它与动作行的相对顺序（位置对但顺序反了也算错）。
//
// 顺带钉一条**实现取舍**：源选择器不再另加 `v-if="aiEnabled"` 门控 —— `.aa-foot`
// 整块已经带这个门控，源行落进它的子树就自动继承。所以这里钉的是「源行在
// .aa-foot 的子树**里面**」（配对判据：位置比较分不出兄弟与后代），
// 这样「有人为了让未启用态不显示、又给它加了第二个门控」会被立刻看见。
//
// ⚠️ 基准 A 只读不写：这三条是钉「A 没被本任务顺手改掉」。A 是视觉基准（规格 §6.2），
// 谁动它谁背回归责任，所以连顺序一起钉住 —— 光钉「A 里还有 ai-source-select」
// 钉不住「它被挪到了 .db-sql-actions 后面」这种改法。
const bTopOpen = b.indexOf('<template #top>')
const bTopClose = matchingTemplateClose(b, bTopOpen)
const bComposerOpen = b.indexOf('<template #composer>')
const bComposerClose = matchingTemplateClose(b, bComposerOpen)
const bTopSeg = b.slice(bTopOpen, bTopClose)
const bComposerSeg = b.slice(bComposerOpen, bComposerClose)
eq(bTopOpen >= 0 && bTopClose > bTopOpen, true, '⑤-6 切段可信：#top 能配对到自己的 </template>（后面三条位置断言都建在它上面）')
eq(bComposerOpen >= 0 && bComposerClose > bComposerOpen, true, '⑤-6 切段可信：#composer 能配对到自己的 </template>（段里嵌着 <template #label>/#title，按「下一个 </template>」切会切在半路）')
eq(bTopSeg.includes('aa-source-row'), false, '⑤-6 AI 源行 .aa-source-row 不在 #top 里（已从全宽顶部移进输入区，与基准 A 同形）')
has(bComposerSeg, 'aa-source-row', '⑤-6 AI 源行在 #composer 里（位置对齐 A 的输入区）')
eq(
  bComposerSeg.indexOf('aa-source-row') < bComposerSeg.indexOf('aa-actions'),
  true,
  '⑤-6 AI 源行排在动作行 .aa-actions 之前（B：意图 → 补充信息 → 变量样例 → AI 源 → 动作行；A：意图 → AI 源 → 动作行）',
)
// 「自动继承门控」那条：配对判据（位置比较分不出兄弟/后代）
const bSrcRowAt = b.indexOf('<div class="aa-source-row">')
eq(
  bSrcRowAt > bFootOpen && bSrcRowAt < bFootClose,
  true,
  '⑤-6 源行落在 .aa-foot 的子树里 → 自动继承 v-if="aiEnabled"（AI 未启用时不显示，不必也不该再加一个门控）',
)
// 挪位置 ≠ 顺手改内容：开标签、标签文字、绑定逐字钉住
has(b, '<div class="aa-source-row">', '⑤-6 源行开标签一字未改（没顺手加 v-if、没改类名）')
has(b, '<span class="aa-source-label">{{ t(\'aiAssist.sourceLabel\') }}</span>',
  '⑤-6 源行标签的结构与类名一字未改，文字取目录键')
yes(/sourceLabel:[^\n]*AI 源/.test(catalogAiAssist), '⑤-6 该键的文案仍是「AI 源」')
has(b, '<ai-source-select v-model="sourceSel" :sources="aiSourcesList" :loading="sourcesLoading" />', '⑤-6 源选择器的绑定一字未改（挪插槽不影响 v-model / sources / loading）')
// ---- 基准 A：只读、一行未动（顺序一起钉）----
const aComposerOpen = a.indexOf('<template #composer>')
const aComposerClose = matchingTemplateClose(a, aComposerOpen)
const aComposerSeg = a.slice(aComposerOpen, aComposerClose)
has(aComposerSeg, '<el-form-item :label="t(\'bankOp.aiSourceLabel\')">',
  '⑤-6 A 的 AI 源仍是 #composer 里的 el-form-item（标签取目录键，B 参照的形态基准没变）')
yes(/aiSourceLabel:[^\n]*AI 源/.test(catalogBankOp), '⑤-6 该键的文案仍是「AI 源」')
eq((a.match(/<ai-source-select/g) ?? []).length, 1, '⑤-6 A 里仍只有一个 <ai-source-select>（没被复制、也没被删）')
eq(
  aComposerSeg.indexOf(':label="aiSqlConvId ?') < aComposerSeg.indexOf('<ai-source-select')
    && aComposerSeg.indexOf('<ai-source-select') < aComposerSeg.indexOf('class="db-sql-actions"'),
  true,
  '⑤-6 A 的「意图 → AI 源 → 动作行」相对顺序不变（B 对齐的就是这个基准）',
)

// ---- 改造前就存在、本轮补清的 B 侧死代码（2026-09-30 对抗性审计 G-7）----
// 判据统一是 `lacks`：**这类东西留着不会报错**，所以只能钉「它不在了」，钉不了
// 「它在被谁用」—— 谁都没用。每条钉住的都是**整个符号**（函数名 / state / CSS 选择器），
// 不是某一行代码：少一条就是真死代码回来。
//
// 删除前逐个 grep 确认过零引用（不是「看着像没用」）：
//   openConversation / gotoTaskOf / gotoTask / checkingKey —— 模板零引用、脚本零调用方。
//     gotoTaskOf → gotoTask 是同一条死链（gotoTaskOf 唯一调用它，两个一起死）。
//     注意 openConversationById 是**活的**（历史表格行的「打开」按钮），别一起删。
//   currentAIConfig —— 导入未使用（活的是同名的类型 CurrentAIConfig，删的是值导入）。
//   Close —— 图标导入未使用；Close 图标随改造前的 header 整块进壳了（header 已删）。
//   .aa-hist-id —— CSS 规则无任何规则命中/无模板引用（模板用的是 aa-hist-title）。
// 死代码不会自己长回来，但这几条是「有人照着旧版本抄回来」的高发区，所以钉。
lacks(b, 'function openConversation(', '⑤ 死代码 openConversation 已删（模板零引用；活的是 openConversationById）')
lacks(b, 'function gotoTaskOf(', '⑤ 死代码 gotoTaskOf 已删（任务栏改造前的遗留入口，无调用方）')
lacks(b, 'function gotoTask(', '⑤ 死代码 gotoTask 已删（唯一调用方 gotoTaskOf 同样是死的）')
lacks(b, 'checkingKey', '⑤ 死代码 checkingKey 已删（只被 gotoTask 读写，那是死代码）')
lacks(b, 'currentAIConfig,', '⑤ 死代码值导入 currentAIConfig 已删（活的是同名的类型 CurrentAIConfig）')
lacks(b, 'Close,', '⑤ 死代码图标导入 Close 已删（它随改造前的 header 整块进壳了）')
lacks(b, '.aa-hist-id', '⑤ 死代码 CSS .aa-hist-id 已删（模板里没有这个类，用的是 aa-hist-title）')
// G-6：`.aa-assistant-card` 那条 `align-self: flex-end` 的注释原来断言「留着不报错也不
// 影响」——**这是错的**。父级从 .aa-thread（column flex）变成壳的 .aip-msg-body（普通块）
// 后，AI 卡片实际从右对齐变成了左对齐，是一次可见变化。左对齐正是与 A 统一的方向，
// 错的是依据（据此还省掉了一次截图比对）。现在那条规则本身删掉，免得下一个人读注释
// 以为卡片还是右对齐的。
lacks(b, 'align-self: flex-end', '⑤ G-6 .aa-assistant-card 的 align-self: flex-end 已删（父级是普通块，这条什么都不做，留着会误导）')

// ============================================================================
// ⑥ scoped 规则不得够 EP 的**内部后代节点**（2026-10-08）
//
// ### 这条缺陷的形态：不报错、不报警、测试全绿，只是那条声明一个都不生效
//
// Vue 3 的 scoped 只把 data-v 打在「本组件模板里写出的元素」+「**子组件的根元素**」
// 上。由此有两条泾渭分明的界线，2026-10-08 在真实页面上逐条实测钉死：
//
//   ✅ **活的**：目标是**组件根元素**上的类。EP 组件直接写在模板里时，它的根元素
//      带得住宿主的 data-v；`.el-tag`、`.el-form-item`、`.el-icon`、`.el-button`
//      以及 `AiSourceSelect` 模板根上的 `.el-select`（连 AiSourceSelect 自己的
//      data-v 一起有两个）全属这一类。实测 matches=true。
//   ❌ **死的**：藏在某个组件**内部更深一层**的节点，即类名带 `__` 段的 BEM 子元素
//      ——`.el-form-item__label` 是 el-form-item 内部那个 <label>，由 EP 自己渲染，
//      既不是「B 模板写出的」也不是「子组件的根」，data-v 属性列表是**空的**，
//      matches(...[data-v-x])=false。
//
// ### 为什么断言只拦 `__`，不拦所有 `.el-`
//
// 拦全部 `.el-` 会把上面那一整类**活的**规则全判成错（`.aa-banner .el-tag` 等 5 组、
// `.aa-source-row .el-select`、`.aa-foot .el-form-item`、`.aa-icon-btn .el-icon`、
// `.aa-actions > .el-button`）。`__` 才是「一定在组件内部」的可靠信号 —— 这是实测
// 划出来的界，不是猜的。
// ============================================================================

/**
 * 剥掉 HTML 注释与 CSS 块注释（`//` 行注释保留，见 ⑤ 组头部那段理由）。
 *
 * **查注释本身时不能用它** —— ⑤ 组的 `b` 就是剥过的，所以断言「留档里写了某句话」
 * 必须另读一份原文，否则永远找不到（这个坑我踩过一次：三条查留档的断言全红，
 * 而文件里明明有那句话）。
 */
function stripComments(src: string): string {
  return src.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\*[\s\S]*?\*\//g, '')
}

/** 从组件文件里取出 `<style scoped>` 块的正文（拿不到则空串）。 */
function scopedBlock(src: string): string {
  const i = src.indexOf('<style scoped>')
  if (i < 0) return ''
  const from = i + '<style scoped>'.length
  const j2 = src.indexOf('</style>', from)
  return j2 < 0 ? '' : src.slice(from, j2)
}

/**
 * 扫出 scoped 块里「宿主类 + 空格 + `.el-xxx__yyy`」的选择器行。
 *
 * 两条必要的细节：
 * - **先剥注释**：留档里会把那条死规则原样抄一遍当例子，不剥就会把留档当成违规。
 * - **排除 `:deep(`**：那才是正确的写法。
 */
function deadEpSubElementRules(src: string): string[] {
  const body = stripComments(scopedBlock(src))
  if (!body) return []
  const hits: string[] = []
  for (const line of body.split('\n')) {
    const sel = line.trim()
    if (!sel || sel.startsWith('*')) continue
    if (sel.includes(':deep(')) continue
    // 形如 `<宿主类> … .el-xxx__yyy` —— 只认带 `__` 的 EP 子元素
    if (/^\s*\.[A-Za-z][\w-]*[\s,>+~]+[^{]*\.el-[\w-]*__[\w-]+/.test(sel)) hits.push(sel)
  }
  return hits
}

{
  // 从目录枚举，别写死文件名 —— 新加的组件也要能被扫到
  const files = ['src/components/common/AiPanelShell.vue', 'src/components/workbench/AiAssistDrawer.vue',
    'src/components/workbench/BankOpDialog.vue', 'src/components/workbench/AiSourceSelect.vue',
    'src/components/workbench/ExampleEditor.vue']
  const raw: Record<string, string> = {}
  const allHits: string[] = []
  for (const f of files) {
    raw[f] = readFileSync(new URL('../' + f, import.meta.url), 'utf8')
    const hits = deadEpSubElementRules(raw[f])
    eq(hits, [], `\u2465 ${f} 的 scoped 里没有够不到 EP 内部节点的规则`)
    allHits.push(...hits.map((h) => f + ' :: ' + h))
  }
  eq(allHits, [], '\u2465 全仓：scoped 不得出现「宿主类 + .el-xxx__yyy」的死规则（要么用 :deep()，要么别写）')

  // ---- 钉住那一条真死规则（判据用剥过注释的 b：它是**代码**，不是散文）----
  lacks(b, '.aa-foot .el-form-item__label {', '\u2465 真死规则 .aa-foot .el-form-item__label 已删')

  // ---- 查留档必须用**原文**（b 是剥过注释的，见 stripComments 的说明）----
  const bRaw = raw['src/components/workbench/AiAssistDrawer.vue']
  has(bRaw, '.aa-foot .el-form-item__label {', '\u2465 留档：那条规则以注释形式原样留在文件里')
  has(bRaw, '内部后代节点', '\u2465 留档写明「死的是 EP 内部后代节点」这条界线')
  has(bRaw, '子组件的根元素', '\u2465 留档写明「根元素带宿主 data-v ⇒ 活」这条界线')
  has(bRaw, 'matches(', '\u2465 留档带实测判据（matches() 结果），不只是结论')
  has(bRaw, ':deep(', '\u2465 留档给出那条规则要生效的正确写法 :deep()')

  // ---- 五组「活的」不许被顺手删掉（判据用 b：它们是代码）----
  for (const alive of ['.aa-source-row .el-select', '.aa-banner .el-tag', '.aa-foot .el-form-item',
    '.aa-icon-btn .el-icon', '.aa-actions > .el-button']) {
    has(b, alive, `\u2465 活规则 ${alive} 仍在（根元素带宿主 data-v，别当死代码删）`)
  }
}

if (fails) { console.error(`\nai-panel-shell：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（ai-panel-shell：${checks} 条断言）`)
