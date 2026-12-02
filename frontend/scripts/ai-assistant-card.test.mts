/**
 * TaskStepCard 守卫（spec §5.3，2026-11-04）。
 *
 * 钉 TaskStepCard.vue 的结构契约：props、活跃轮询清单（七态，不含 blocked）、
 * 审批链路、clarifications 提交、五类操作、卸载清 timer；以及 TaskFeed 已删。
 * 断言用精确形状（含子串陷阱教训：'blocked' 用负向清单钉，不做子串匹配）。
 */
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import { bodyOf, countOf, ifBlocks, stripComments } from './guard-source.mts'
import { auditAssistantVhtml } from './assistant-v-html-audit.mts'
import { ACTIVE_TASK_STATUSES } from '../src/components/assistant/taskFocus.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const cardPath = 'src/components/assistant/TaskStepCard.vue'
yes(existsSync(`${root}${cardPath}`), 'TaskStepCard.vue 存在')

if (existsSync(`${root}${cardPath}`)) {
  const card = read(cardPath)
  // Task 8 安全渲染断言要编译模板：parse 一次，descriptor 与编译产物共用。
  const cardParsed = parse(card, { filename: 'TaskStepCard.vue' })
  const cardDescriptor = cardParsed.descriptor

  yes(/defineProps<\{[^}]*taskId\?:\s*number\s*\|\s*null[^}]*initialTask\?:\s*V2Task\s*\|\s*null[^}]*isCurrent\?:\s*boolean[^}]*pollEnabled\?:\s*boolean[^}]*referenceImages\?:\s*AssistantMessageImage\[\]\s*\|\s*null[^}]*\}>/.test(card),
    'props：taskId + initialTask + isCurrent/pollEnabled/referenceImages 均可空')
  // Vue 布尔 prop 缺省会变 false：isCurrent/pollEnabled 必须显式 withDefaults(true)，
  // 否则每张卡默认被当成非当前卡、永不轮询。
  yes(/withDefaults\(defineProps<\{[\s\S]*?\}>\(\),\s*\{[^}]*isCurrent:\s*true[^}]*pollEnabled:\s*true[^}]*\}/.test(card),
    'isCurrent / pollEnabled 缺省为 true（withDefaults）')

  // 活跃轮询清单：常量只在 taskFocus.ts 定义一次，直接读共享真源。
  // 正向子串匹配会让"清单多出 blocked"假绿（2026-11-04 变异实证）。
  yes(JSON.stringify([...ACTIVE_TASK_STATUSES]) === JSON.stringify(['queued','running','awaiting_approval','needs_clarification','cancelling','replanning','awaiting_plan_confirmation','awaiting_outline','awaiting_checkpoint']),
    `活跃轮询清单恰好九态（实际：${ACTIVE_TASK_STATUSES.join('/') || '空'}）`)

  // 按钮显隐走服务端 allowed_actions（state.py 矩阵是唯一真源）。
  yes(/function canTask\(action: string\): boolean/.test(card)
    && /task\.value\?\.allowed_actions/.test(card),
    'canTask 读服务端 allowed_actions，不手写第二份状态清单')
  for (const action of ['approve', 'retry', 'pause', 'cancel', 'edit']) {
    yes(new RegExp(`canTask\\('${action}'\\)`).test(card), `「${action}」按钮受 allowed_actions 约束`)
  }

  // 新状态的中英文案：statusLabel 是 key 查表，缺键会原样显示英文状态名。
  for (const locale of ['zh-CN', 'en']) {
    const messages = read(`src/locales/${locale}/aiAssistant.ts`)
    const statuses = messages.match(/v2Status:\s*\{([^}]*)\}/)?.[1] ?? ''
    for (const state of ['replanning', 'awaiting_plan_confirmation']) {
      yes(new RegExp(`${state}:`).test(statuses), `${locale} 有 v2Status.${state} 文案`)
    }
  }

  // 审批链路：非 per_action 步骤 grant 先签发、approve 后确认（TaskFeed 既有
  // 顺序）；per_action（删除类）没有会话级预授权，调 grant 必 400。
  const approveBody = card.match(/async function approve\([\s\S]*?\n\}/)?.[0] ?? ''
  yes(/step\.grant_mode !== 'per_action'[\s\S]{0,120}grantV2Step\(/.test(approveBody),
    'per_action 步骤跳过 grantV2Step')
  yes(/grantV2Step\(/.test(approveBody) && approveBody.indexOf('grantV2Step(') < approveBody.indexOf('approveV2Step('),
    '普通步骤 grantV2Step 先行 + approveV2Step 后确认')

  yes(/answerV2Clarifications\(/.test(card), 'needs_clarification → answerV2Clarifications')
  yes(/function resetAfterRevision\([\s\S]{0,500}clarificationDrafts\.value = \{\}/.test(card),
    'revision 变化清空澄清草稿（旧问题答案不能带到新提案）')
  yes(/if \(!sameTask\)[\s\S]{0,200}clarificationDrafts\.value = \{\}/.test(card),
    '切换任务清空澄清草稿（同 key 不跨任务复用）')
  yes(/answerV2Clarifications\([\s\S]{0,80}current\.revision/.test(card),
    '回答澄清回传当前 revision（与提案 If-Match 同口径；合同不变，只跟随局部变量重命名）')
  yes(/task\.status === 'needs_clarification' && task\.clarifications\?\.length/.test(card),
    '澄清表单只在 needs_clarification 展示，避免已可确认状态出现死表单')
  yes(/pauseV2Task\(/.test(card), '暂停 → pauseV2Task')
  yes(/resumeV2Task\(/.test(card), '继续 → resumeV2Task')
  yes(/cancelV2Task\(/.test(card), '取消 → cancelV2Task')
  yes(/retryV2Step\(/.test(card), '重试 → retryV2Step')

  yes(/onUnmounted\(\(\) =>\s*\{[\s\S]{0,80}clearInterval/.test(card), '卸载清轮询 timer')
  // initialTask 非空时首渲免请求
  yes(/initialTask/.test(card) && /getV2Task\(/.test(card), 'initialTask 免首拉 + getV2Task 恢复路径并存')
  const applyBody = card.match(/function applyTask\([\s\S]*?\n\}/)?.[0] ?? ''

  // 2026-11-16：查看与修改合并为「默认只读面板 + 面板内编辑」。
  // 旧判据要求不可编辑时完全不渲染表单；新判据要求表单始终只读渲染，
  // 只有 editMode（由 canEditStep 门控的 startEdit 置位）才产生输入控件。
  yes(/<StepInputForm[\s\S]{0,240}:view-only="!editMode\[step\.step_key\]"/.test(card),
    'StepInputForm 默认只读；只有 editMode 才渲染可输入控件（completed 不能继续输入）')
  yes(/editMode\.value\[step\.step_key\] && !canEditStep\(step\)/.test(applyBody)
    && /clearStepDraft\(key\)/.test(applyBody),
    'applyTask 退出已不可编辑步骤的编辑态并清草稿')

  // 2026-11-06：批准执行后要有成功反馈 + 页面刷新信号。
  // 转换必须**先算后覆盖**，否则 prev 已被写成 next，永远算不出新完成步骤。
  const diffAt = applyBody.indexOf('diffTaskProgress(')
  const assignAt = applyBody.indexOf('task.value = next')
  yes(diffAt >= 0 && assignAt >= 0 && diffAt < assignAt,
    'applyTask 先 diffTaskProgress 后覆盖 task.value')
  // Task 8 fix round 1：160 字符窗口对「条件里删掉 enteredCompleted」「改回
  // visibleKeys.length > 0」都无判别力（bd 审计实测）。改用 AST：取 body 含
  // v2TaskCompleted 的 if 块，条件精确匹配——toast 必须与广播同源。
  const applyCode = stripComments(applyBody)
  const taskDoneBlocks = ifBlocks(applyCode)
    .filter((b) => b.body.includes("ElMessage.success(t('aiAssistant.v2TaskCompleted'))"))
  yes(taskDoneBlocks.length === 1,
    `「任务完成」toast 恰好落在一个 if 块内（实际 ${taskDoneBlocks.length} 个）`)
  yes((taskDoneBlocks[0]?.cond ?? '') === 'diff.enteredCompleted && shouldNotifyTaskProgress(diff, next.steps)',
    `「任务完成」toast 条件 = enteredCompleted && shouldNotifyTaskProgress(diff, next.steps)（实际：${taskDoneBlocks[0]?.cond ?? '无'}）`)
  // Ruling 19（Task 8）：成功计数走 visibleCompletedStepKeys helper（prefill-only
  // 完成不算可见进度）；raw newlyCompletedStepKeys.length 不再驱动 toast。
  yes(/visibleKeys\.length > 0[\s\S]{0,220}ElMessage\.success\([\s\S]{0,120}v2StepCompleted/.test(applyBody),
    '未整体完成但可见步骤新完成 → v2StepCompleted 提示（计数剔除 prefill）')
  yes(/diff\.enteredFailed[\s\S]{0,100}ElMessage\.error\(t\('aiAssistant\.v2TaskFailed'\)/.test(applyBody),
    '任务进入 failed/blocked → v2TaskFailed 错误提示')
  // 广播必须**有条件**：裸调用会让活跃任务的每次 3s 轮询都广播一次，
  // 工作台跟着反复重拉目录树。只断言「emit 后 180 字符内出现 project_id」
  // 是形状巧合（把 if 删成无条件调用仍全绿——2026-11-06 审计 P1 实测）。
  const emitBlocks = ifBlocks(applyCode).filter((b) => b.body.includes('emitAssistantApplied('))
  yes(emitBlocks.length === 1,
    `广播恰好落在一个 if 块内（实际 ${emitBlocks.length} 个；无条件调用会红）`)
  // Ruling 19（Task 8）：广播条件带 steps —— prefill-only 完成不计为可见进度。
  yes((emitBlocks[0]?.cond ?? '') === 'shouldNotifyTaskProgress(diff, next.steps)',
    `广播条件 = shouldNotifyTaskProgress(diff, next.steps)（实际：${emitBlocks[0]?.cond ?? '无'}）`)
  yes(countOf(applyCode, 'emitAssistantApplied(') === 1,
    '广播恰好一次（块外再调会绕过条件）')
  yes(/project_id:\s*next\.project_id/.test(emitBlocks[0]?.body ?? ''),
    '广播带 next.project_id（工作台按项目过滤）')
  const seqAt = applyCode.indexOf('refreshSequence += 1')
  yes(seqAt >= 0 && seqAt < applyCode.indexOf('task.value = next'),
    '动作响应先作废在飞轮询（旧快照晚到不覆盖新状态）')
  // 只钉"自增"不够：把 refresh()/refreshTask() 里消费序号的复检删掉，
  // 旧轮询仍然会晚到覆盖新状态，而自增与纯函数测试全绿（第二轮审计 P1 实测）。
  // 两端都要钉：谁自增、谁在应用前复检。
  const cardCode = stripComments(card)
  for (const name of ['refresh', 'refreshTask'] as const) {
    const body = bodyOf(cardCode, `async function ${name}()`)
    const checkAt = body.indexOf('if (sequence !== refreshSequence) return')
    yes(/const sequence = \+\+refreshSequence/.test(body) && checkAt > 0
      && checkAt < body.indexOf('applyTask(next)'),
      `${name}：应用响应前复检请求序号（旧响应丢弃）`)
  }
  yes(countOf(cardCode, 'emitAssistantApplied(') === 1,
    '整份组件里广播调用恰好一次（别处再加无条件广播会红）')
  yes(/import \{ emitAssistantApplied \} from '@\/utils\/assistantApplied'/.test(card)
    && /diffTaskProgress, shouldNotifyTaskProgress, visibleCompletedStepKeys/.test(card),
    '成功反馈复用 assistantApplied 与纯函数 diffTaskProgress/shouldNotifyTaskProgress/visibleCompletedStepKeys')

  // 用户反馈 2026-11-04：原始步骤输入/输出 JSON 把内部契约字段
  // （api_id / status_code / response_body …）直接展示给终端用户 →
  // 卡片不再渲染原始 payload。
  yes(!/JSON\.stringify\(\{\s*input:\s*step\.input/.test(card),
    '不向用户展示原始步骤输入/输出 JSON（防内部契约泄露）')
  // 替代物：planner 产出的自然语言 preview（旧任务回落 rationale）。
  yes(/function stepPreview\([\s\S]{0,800}found\?\.preview \|\| found\?\.rationale/.test(card),
    'stepPreview 优先 plan.preview，旧任务回落 rationale')
  const cardTpl = cardDescriptor.template.content
  const safeCompiled = compileTemplate({
    source: cardTpl, filename: 'TaskStepCard.vue', id: 'card-safety',
  })
  // Ruling 44：v-html / innerHTML sound 白名单只认单一总入口 helper。
  const vhtmlProblems = auditAssistantVhtml(card)
  yes(vhtmlProblems.length === 0,
    `TaskStepCard v-html/innerHTML 单一总入口零问题（实际 ${JSON.stringify(vhtmlProblems)}）`)
  yes(/<pre>\{\{ sqlDisplayText\(step\) \}\}<\/pre>/.test(cardTpl)
    && safeCompiled.code.includes('createElementVNode("pre"')
    && /createElementVNode\("pre"[^\n]*_toDisplayString\(_ctx\.sqlDisplayText\(step\)\)/.test(safeCompiled.code)
    && /foldCode\(/.test(card) && /isCodeCollapsible\(/.test(card),
    'SQL 只读块仍是 <pre> 纯文本插值（编译产物为 _toDisplayString，折叠复用 Task 7 纯函数）')
  // 发布闸门的「精确 2 次」判据不能写成恒真：用 TS AST 钉住它比较的是
  // dynamicHtml.length 与数字 2，且右侧不是被改写的 0 / dynamicHtml.length。
  const prefillGuard = ts.createSourceFile(
    'ai-assistant-prefill.test.mts', read('scripts/ai-assistant-prefill.test.mts'),
    ts.ScriptTarget.Latest, true, ts.ScriptKind.TS,
  )
  const exactCountCalls: ts.CallExpression[] = []
  const collectCalls = (node: ts.Node): void => {
    if (ts.isCallExpression(node) && node.expression.getText(prefillGuard).endsWith('equal')) {
      exactCountCalls.push(node)
    }
    ts.forEachChild(node, collectCalls)
  }
  collectCalls(prefillGuard)
  const exactCountCall = exactCountCalls.find((call) =>
    call.arguments[0]?.getText(prefillGuard) === 'dynamicHtml.length'
    && call.arguments[1]?.getText(prefillGuard) === '2')
  yes(exactCountCall !== undefined,
    '发布闸门用 AST 钉住 innerHTML: _ctx. 精确 2 次（改成恒真计数必红）')
  yes(/innerHTML: _ctx\\\.\(\[\^\\n,\]\+\)/.test(read('scripts/ai-assistant-prefill.test.mts')),
    '发布闸门按动态 innerHTML: _ctx. 口径计数（不硬编码总 innerHTML 子串数）')
  // SQL 展示经 foldCode/isCodeCollapsible 纯函数；<pre> 插值由上方编译级判据钉住。
  yes(/import \{ copyToClipboard \} from '@\/utils\/clipboard'/.test(card)
    && /copyToClipboard\(sql\)/.test(card),
    '复制 SQL 走 copyToClipboard 单一真源（失败降级文案 copyFailed）')
  // 用户 2026-11-04：任务卡没有下边距，紧接着的用户消息看起来「合并」了。
  const tscCss = card.match(/\.tsc\s*\{([^}]*)\}/s)?.[1] ?? ''
  yes(/margin-bottom:\s*12px/.test(tscCss), '任务卡与下一条消息保持 12px 间距（与 .ai-msg 一致）')

  // 错误文案：英文界面优先用后端下发的 error_message_en；旧任务/中文界面
  // 回落落库原文。先 en 后 message 的顺序是判据本身——反过来等于英文界面
  // 永远显示中文，守卫却仍是绿的。
  const errorFn = card.match(/function stepErrorText\([\s\S]*?\n\}/)?.[0] ?? ''
  const enAt = errorFn.indexOf('step.error_message_en')
  const localeAt = errorFn.indexOf("locale.value === 'en'")
  // 负向先行：`step.error_message_en` 本身含 `step.error_message`，裸
  // indexOf 会让「message 在前」永远成立（子串陷阱）。
  const msgAt = /step\.error_message(?!_en)/.exec(errorFn)?.index ?? -1
  yes(enAt >= 0 && localeAt >= 0 && msgAt >= 0 && enAt < msgAt,
    'stepErrorText 在英文界面优先 error_message_en，其余回落 error_message')

  // error_detail 是持久化字段：重试成功/重新排队后前端必须按状态隐藏，
  // 否则后端漏清一次就会把上一轮的错误文案一直挂在步骤卡上。
  const visibleFn = card.match(/function stepErrorVisible\([\s\S]*?\n\}/)?.[0] ?? ''
  yes(
    /step\.status === 'failed'/.test(visibleFn)
      && /step\.status === 'blocked'/.test(visibleFn),
    'stepErrorVisible 只在 failed / blocked 状态展示错误',
  )
  yes(/stepErrorVisible\(step\)/.test(errorFn), 'stepErrorText 走状态门')
  // 2026-11-16 用户实拍：步骤卡把 api_reference_outside_context 这类机器码
  // 单独作为一行展示。机器码只用于内部诊断，不能出现在任何渲染节点里。
  // 判据用编译产物 + TS AST，不钉类名/操作符形状：任何文本插值都会变成
  // _toDisplayString / _vText，任何裸 error_code 返回值都会被 AST 抓住。
  const displayLeaks = [
    /_toDisplayString\([^)]*\berror_code\b/,
    /_vText\([^)]*\berror_code\b/,
    /_createTextVNode\([^)]*\berror_code\b/,
    /innerHTML:\s*[^,}]*\berror_code\b/,
    /title:\s*[^,}]*\berror_code\b/,
    /"aria-label":\s*[^,}]*\berror_code\b/,
  ].filter((re) => re.test(safeCompiled.code))
  yes(displayLeaks.length === 0,
    `模板不把 error_code 渲染成文本/标题/ARIA（命中 ${displayLeaks.length} 条）`)
  const scriptAst = ts.createSourceFile(
    'TaskStepCard.ts', cardDescriptor.scriptSetup!.content,
    ts.ScriptTarget.Latest, true, ts.ScriptKind.TS,
  )
  let errorTextFn: ts.FunctionDeclaration | undefined
  const findErrorTextFn = (node: ts.Node): void => {
    if (ts.isFunctionDeclaration(node) && node.name?.text === 'stepErrorText') {
      errorTextFn = node
      return
    }
    ts.forEachChild(node, findErrorTextFn)
  }
  findErrorTextFn(scriptAst)
  const refsErrorCode = (node: ts.Node): boolean => {
    let found = false
    const visit = (n: ts.Node): void => {
      if (ts.isPropertyAccessExpression(n) && n.getText(scriptAst) === 'step.error_code') found = true
      ts.forEachChild(n, visit)
    }
    visit(node)
    return found
  }
  const leakingReturns: string[] = []
  const walkReturns = (node: ts.Node): void => {
    if (ts.isReturnStatement(node) && node.expression) {
      const value = node.expression
      if (ts.isConditionalExpression(value)) {
        // 条件里可以比较 error_code；分支的值才是展示给用户的内容。
        if (refsErrorCode(value.whenTrue) || refsErrorCode(value.whenFalse)) {
          leakingReturns.push(value.getText(scriptAst))
        }
      } else if (refsErrorCode(value)) {
        leakingReturns.push(value.getText(scriptAst))
      }
    }
    ts.forEachChild(node, walkReturns)
  }
  if (errorTextFn) walkReturns(errorTextFn)
  yes(errorTextFn !== undefined && leakingReturns.length === 0,
    `stepErrorText 的返回值不含裸 error_code（实际 ${JSON.stringify(leakingReturns)}）`)
  yes(/v2FocusBlocked/.test(errorFn) && /v2FocusFailed/.test(errorFn),
    '无持久化文案时按状态给可操作提示')
  yes(
    /step\.error_code === 'ai_permission_denied'[\s\S]{0,80}return ''/.test(errorFn),
    '权限拒绝交给专用提示块，不重复泛化失败文案',
  )

  // 2026-11-16 用户实拍：update 表单只带业务字段，模板名空白时看不出改的是
  // 哪个接口/模板。后端 form.targets 下发实体名称；卡片只渲染名称，查不到
  // 名称时用占位，绝不回落裸 id（用户在页面上看不到内部 id）。
  yes(/step\.form\?\.targets\?\.length/.test(card)
    && /target\.display_value \|\| t\('aiAssistant\.v2TargetUnknown'\)/.test(card)
    && !/target\.display_value \?\? target\.value/.test(card),
    '目标对象只展示名称/占位，不渲染内部 id')
  const formValuesBody = card.match(/function formValues\([\s\S]*?\n\}/)?.[0] ?? ''
  yes(/step\.form\?\.fields/.test(formValuesBody) && !/targets/.test(formValuesBody),
    '目标 id 不进入表单草稿/PATCH 基线（只读展示）')
  const toolFormsSrc = read('../backend/app/services/ai_assistant/v2/tool_forms.py')
  yes(/class TargetField\b/.test(toolFormsSrc)
    && /TargetField\("api_id", "aiAssistant\.form\.api\.id", "api"\)/.test(toolFormsSrc)
    && /TargetField\("example_id", "aiAssistant\.form\.example\.id", "example"\)/.test(toolFormsSrc)
    && /TargetField\(\s*"operation_id", "aiAssistant\.form\.bankOp\.id", "bank_operation",?/.test(toolFormsSrc),
    '后端 TargetField 带实体类别，供路由解析名称（接口/模板/操作）')
  for (const locale of ['zh-CN', 'en']) {
    const messages = read(`src/locales/${locale}/aiAssistant.ts`)
    yes(/v2TargetTitle:/.test(messages), `${locale} 有目标对象标题`)
    yes(/v2TargetUnknown:/.test(messages), `${locale} 有目标不可见占位文案`)
    for (const group of ['project', 'api', 'example', 'bankOp']) {
      yes(new RegExp(`${group}:\\s*\\{[^}]*\\bid:`).test(messages),
        `${locale} 有 form.${group}.id 文案`)
    }
  }
}

// 历史恢复路径（Task 7）：dock 里带 taskId 的消息渲染 TaskStepCard
const dockCode = read('src/components/assistant/AiAssistantDock.vue')
yes(/<TaskStepCard[\s\S]*?:task-id="m\.taskId"/.test(dockCode),
  '带 taskId 的消息渲染 TaskStepCard（历史恢复）')
yes(/:initial-task="taskCards\.find\(/.test(dockCode),
  '本地缓存命中传 initialTask（免首拉），未命中组件自拉')

// TaskFeed 已删（吸收完成），page-style 钉点随之迁移
yes(!existsSync(`${root}src/components/assistant/AiAssistantTaskFeed.vue`), 'AiAssistantTaskFeed.vue 已删除')
const pageStyle = read('scripts/page-style.test.mts')
yes(!/AiAssistantTaskFeed/.test(pageStyle), 'page-style 守卫无 TaskFeed 残留钉点')

// Task 11（跨文件联动）：ActionCard 的页面写回 / 变量推荐已接线。行为与 R26
// 负向断言在 scripts/action-card-apply-target.test.mts，这里不写第二份判据。
const actionCard = read('src/components/assistant/ActionCard.vue')
yes(/actionApplyEditor/.test(actionCard) && /actionFillForm/.test(actionCard)
  && /actionRecommendedVars/.test(actionCard),
  'ActionCard 已接入页面写回与变量推荐按钮')

// 小节标题可读性（2026-11-16 用户实拍：10px 次要色在卡片里像脚注，与 12px
// 正文分不开）：摘要「计划/将执行/注意」与步骤正文小节必须 12px 加粗主色。
// 不加侧边色条（设计钩子 side-tab 裁决）。按选择器规则体求值，不做全文子串
// 匹配——别处的 12px/700 会让断言假绿（本仓库已踩过）。
const styleSource = (parse(read(cardPath), { filename: 'TaskStepCard.vue' }).descriptor.styles[0]?.content ?? '')
// 注释必须先剥掉：否则注释会粘在紧随其后的规则前缀上，selector 精确匹配失配；
// 同时防止注释里提到的选择器被当成真规则（"0 处命中"与"真没问题"输出一样）。
const cssText = styleSource.replace(/\/\*[\s\S]*?\*\//g, '')
/** 所有可能作用到该 class 的规则体：选择器里出现该 class 就算——包括
 *  `.tsc-block .tsc-block-title` 这类后代选择器（特异性更高）与后置同选择器
 *  覆盖（级联里后者生效）。只做精确选择器匹配会漏掉这两类覆盖（审计 P2-1）。 */
function classRuleBodies(className: string): string[] {
  const pattern = new RegExp(`\\.${className}(?![\\w-])`)
  const bodies: string[] = []
  for (const [, prelude, body] of cssText.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (prelude.split(',').some((item) => pattern.test(item))) bodies.push(body)
  }
  return bodies
}
for (const [name, className] of [
  ['摘要小节', 'tsc-doc-title'],
  ['步骤正文小节', 'tsc-block-title'],
] as const) {
  const bodies = classRuleBodies(className)
  yes(bodies.some((body) => /font-size:12px/.test(body) && /font-weight:700/.test(body)
    && /color:var\(--mp-color-text-primary\)/.test(body)),
    `${name}标题有 12px/700/主色的基础规则（实读 ${bodies.length} 条规则）`)
  const conflicts: string[] = []
  for (const body of bodies) {
    for (const [, value] of body.matchAll(/(?:^|[;\s])font-size:\s*([^;]+)/g)) {
      if (value.trim() !== '12px') conflicts.push(`font-size:${value.trim()}`)
    }
    for (const [, value] of body.matchAll(/(?:^|[;\s])font-weight:\s*([^;]+)/g)) {
      if (value.trim() !== '700') conflicts.push(`font-weight:${value.trim()}`)
    }
    for (const [, value] of body.matchAll(/(?:^|[;\s])color:\s*([^;]+)/g)) {
      if (value.trim() !== 'var(--mp-color-text-primary)') conflicts.push(`color:${value.trim()}`)
    }
  }
  yes(conflicts.length === 0,
    `${name}标题没有被后续/更高特异度规则覆盖（冲突：${JSON.stringify(conflicts)}）`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
