/**
 * Task 11 守卫：动作卡 apply_target 按钮、变量推荐与 hydrate 退化。
 *
 * 这一份同时钉四类东西：
 *   1. 源码/双语文案接线（brief Step 1 的键集合 + R50 的一次性导航结果）；
 *   2. 模板 AST 的**负向**边界（R26）：bank_op 卡无论 operation_id 是否非空
 *      都不渲染 C8「确认执行」，经典 C8 update 卡仍必须渲染；
 *   3. 纯函数行为：cardIdentity 只带契约字段、showsServerConfirm 对
 *      bank_op 恒 false、pageTargetOf 只认两个合法目标；
 *   4. assistant.ts 的 hydrate 跳过（R19-a）与 applySqlCard 的 operation_id 回写。
 *
 * 为什么不做「字符串包含」就完事：模板里写满键名而按钮被挪进错误分支时，
 * 字符串断言全绿。R26 的 bank_op update 卡必须用模板 AST 断言其子树**没有**
 * actionConfirm，同时经典分支存在被 showsServerConfirm 驱动的确认按钮。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/action-card-apply-target.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { parse } from '@vue/compiler-sfc'

import {
  cardIdentity,
  pageTargetOf,
  shouldSkipPageHydrate,
  showsPreviewState,
  showsServerConfirm,
} from '../src/utils/assistantPageMatch.ts'
import { navigationNeedsRecovery } from '../src/stores/assistantPageBridge.ts'
import { collectElements, directiveOf, normExpr, textOf } from './guard-sfc.mts'
import { bodyOf, ifBlocks, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function check(label: string, fn: () => void): void {
  try { fn(); yes(true, label) } catch (e) {
    fails++
    console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`)
  }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const cardPath = 'src/components/assistant/ActionCard.vue'
const card = read(cardPath)
const store = read('src/stores/assistant.ts')
const bridge = read('src/stores/assistantPageBridge.ts')
const match = read('src/utils/assistantPageMatch.ts')

const { descriptor, errors } = parse(card, { filename: 'ActionCard.vue' })
yes(errors.length === 0, `ActionCard.vue SFC 解析无错误（${errors.length} 条）`)
if (!descriptor.template || !descriptor.scriptSetup) {
  console.error('✗ ActionCard.vue 缺 template / script setup')
  process.exit(1)
}

/* ------------------------------------------------------------------ */
/* 1) brief Step 1：按钮 / 推荐区 / R50 的源码接线                      */
/* ------------------------------------------------------------------ */
console.log('\n== 1) ActionCard 源码接线 ==')
const KEYS = ['actionApplyEditor', 'actionApplyEditorRun', 'actionApplyEditorSave',
  'actionFillForm', 'actionFillFormRun', 'actionOpenSqlSettings',
  'actionAddSelectedVars', 'actionRecommendedVars', 'actionBankOpMismatch']
for (const k of KEYS) {
  yes(card.includes(k), `ActionCard 缺少 ${k}`)
}
check('ActionCard 接入 addCaptureSuggestions', () =>
  assert.match(card, /addCaptureSuggestions/))
check('ActionCard 接入 openBankOpSettings', () =>
  assert.match(card, /openBankOpSettings/))
check('stale 确认后带 force: true 重试', () =>
  assert.match(card, /force:\s*true/))
check('C8 确认按钮判据走 showsServerConfirm', () =>
  assert.match(card, /showsServerConfirm/))
check('R50 消费 bridge 的一次性导航结果', () =>
  assert.match(card, /consumeNavigationResult/))
check('R50 失败提示走 handoffNavigationFailed', () =>
  assert.match(card, /handoffNavigationFailed/))
check('R50 失败清 handoff 草稿', () =>
  assert.match(card, /clearBankOpDraft/))
yes(!/removeChatItem\(|deleteChatItem\(/.test(card),
  '失败路径不删除 chat item（卡片保留在消息流）')
yes(!/setTimeout\(\s*0\s*\)/.test(card), '禁止 tick 0 路由快照误报判据')
yes(!/router\.afterEach/.test(card), '禁止全局 afterEach 监听承担导航判定')

// 变量推荐默认不勾选：初值空集 + 全选只选可添加行。
check('变量推荐默认不勾选（selectedRows 初值空集）', () =>
  assert.match(card, /const selectedRows = ref\(new Set<number>\(\)\)/))
check('全选只选 action=add 的行', () => {
  const body = bodyOf(card, 'function selectAllRows(')
  assert.ok(body.length > 0, '能切出 selectAllRows 函数体')
  assert.match(body, /row\.action === 'add'/)
  assert.match(body, /selectedRows\.value = next/)
})
check('勾选框由 selectedRows 驱动（不是写死 checked）', () =>
  assert.match(card, /:checked="selectedRows\.has\(i\)"/))
// 任何路径不自动保存：组件里没有变量写入端点调用（SQL apply 也只走页面桥）。
check('ActionCard 不直接调用任何 HTTP 写端点', () => {
  const banned: string[] = []
  const sf = ts.createSourceFile('ActionCard.ts', descriptor.scriptSetup!.content,
    ts.ScriptTarget.ES2022, true, ts.ScriptKind.TS)
  const visit = (node: ts.Node): void => {
    if (ts.isCallExpression(node)) {
      const expr = node.expression.getText(sf).replace(/\s+/g, '')
      // 只认 HTTP 客户端接收者：Set.delete 这类集合操作不是写端点。
      if (/^(api|http|client|axios)\.(request|post|put|patch|delete)$/.test(expr)) banned.push(expr)
      if (/^(fetch|axios)$/.test(expr)) banned.push(expr)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  assert.deepEqual(banned, [], `不得出现写端点调用：${banned.join('; ')}`)
})

// R50：两个真实调用点 await 之后都要消费一次性导航结果。
check('R50 两个 handoff 调用点都消费导航结果（分支/顺序可判）', () => {
  const addBody = bodyOf(card, 'async function addSelectedVars(')
  const openBody = bodyOf(card, 'async function openSqlSettings(')
  assert.ok(addBody.includes('bridge.addCaptureSuggestions('), 'addSelectedVars 调用 addCaptureSuggestions')
  // addSelectedVars 的消费在 navigated 分支里：把条件改成 false 时必须红。
  const addConsumeBlocks = ifBlocks(addBody).filter((b) => b.body.includes('consumeNavigationOutcome'))
  assert.equal(addConsumeBlocks.length, 1, 'addSelectedVars 的消费在且只在一个 if 块里')
  assert.equal(addConsumeBlocks[0]?.cond, "result === 'navigated'",
    '消费只发生在 navigated 分支（改成死代码分支会红）')
  assert.ok(openBody.includes('bridge.openBankOpSettings('), 'openSqlSettings 调用 openBankOpSettings')
  assert.ok(openBody.trimEnd().endsWith('await consumeNavigationOutcome()'),
    'openSqlSettings 在 try/catch 之后消费（包进死代码分支会红）')
})
check('R50 成功（含 duplicated/被接替）不提示不清 handoff，仅 true 才报错', () => {
  const body = bodyOf(card, 'async function consumeNavigationOutcome(')
  assert.ok(body.length > 0, '能切出 consumeNavigationOutcome')
  // 消费必须是函数体第一句：改成 `const result = null` / 放进 if(false) 都红。
  const resultAt = body.indexOf('const result = consumeNavigationResult()')
  assert.ok(resultAt >= 0, 'result 必须直接来自 consumeNavigationResult()')
  const firstReturnAt = body.indexOf('return')
  assert.ok(firstReturnAt < 0 || resultAt < firstReturnAt, '消费前不得提前 return（死代码）')
  const firstIfAt = body.indexOf('if (')
  assert.ok(firstIfAt < 0 || resultAt < firstIfAt, '消费先于任何分支（不能被包进死代码 if）')
  const clearBlocks = ifBlocks(body).filter((b) => b.body.includes('clearBankOpDraft'))
  assert.equal(clearBlocks.length, 1, '清 handoff 在且只在一个 if 块里')
  assert.match(clearBlocks[0]?.cond ?? '', /navigationNeedsRecovery/,
    '清 handoff 的 if 条件走统一判据')
  assert.match(clearBlocks[0]?.body ?? '', /ElMessage\.error\(t\('aiAssistant\.handoffNavigationFailed'\)\)/,
    '失败提示与清 handoff 在同一分支')
  // 把 clear 移到 if 之后 → 上面 clearBlocks 为空/不在块内，必须红。
  assert.match(body, /if \(navigationNeedsRecovery\(result, props\.card\.project_id\)\) \{/)
})
check('R50 行为：ok/duplicated/被接替不要求恢复，blocked/failed 才恢复', () => {
  assert.equal(navigationNeedsRecovery(null, 7), false, '无结果（type=8 被接替）不提示')
  assert.equal(navigationNeedsRecovery(
    { project_id: 7, path: '/projects/7/workbench', outcome: 'ok' }, 7), false,
  'duplicated/正常成功不提示、不清 handoff')
  assert.equal(navigationNeedsRecovery(
    { project_id: 7, path: '/projects/7/workbench', outcome: 'blocked' }, 7), true)
  assert.equal(navigationNeedsRecovery(
    { project_id: 7, path: '/projects/7/workbench', outcome: 'failed' }, 7), true)
  assert.equal(navigationNeedsRecovery(
    { project_id: 8, path: '/projects/8/workbench', outcome: 'ok' }, 7), true,
  '最终项目不一致仍按失败（防御分支，P3-1 已知恒假）')
})

/* ------------------------------------------------------------------ */
/* 1b) 页面匹配单一出口（Task 6 fix round 1）                          */
/* ------------------------------------------------------------------ */
console.log('\n== 1b) 页面匹配单一出口 ==')
const cardCode = stripComments(card)
/** 取 `const <name> =` 到下一个顶层 `const ` 之间的声明文本（去注释源码）。 */
function declOf(code: string, name: string): string {
  const start = code.indexOf(`const ${name} =`)
  if (start < 0) return ''
  const next = code.indexOf('\nconst ', start + 1)
  return code.slice(start, next < 0 ? undefined : next)
}
check('ActionCard 只经 bridge.matchPage 做页面匹配，不再读 currentState', () => {
  assert.match(cardCode, /bridge\.matchPage\(/)
  assert.ok(!/bridge\.currentState\(/.test(cardCode), '不得再读任意 kind 栈顶 state')
  assert.ok(!/const currentPage =/.test(cardCode), 'currentPage 已删除')
})
check('pageMatch 是单次 computed（matched/state/hasProvider 同源）', () => {
  const decl = declOf(cardCode, 'pageMatch')
  assert.ok(decl.length > 0, '存在 pageMatch 声明')
  assert.match(decl, /bridge\.matchPage\(/, 'pageMatch 调用 matchPage')
  assert.match(decl, /target === null \? null\s*:\s*bridge\.matchPage\(/,
    '无 apply_target 时为 null，不误查 provider')
})
check('targetMatched / targetReadonly 由 pageMatch.state 派生', () => {
  const matched = declOf(cardCode, 'targetMatched')
  assert.match(matched, /pageMatch\.value\?\.matched/)
  const readonly = declOf(cardCode, 'targetReadonly')
  assert.match(readonly, /pageMatch\.value\?\.matched/)
  assert.match(readonly, /pageMatch\.value\?\.state\?\.readonly/,
    '只读必须来自命中 provider 的 state，而不是栈顶 currentState')
})
check('targetMismatch 由 hasProvider 派生（覆盖 mismatch + ambiguous）', () => {
  const mismatch = declOf(cardCode, 'targetMismatch')
  assert.ok(mismatch.length > 0, '存在 targetMismatch 声明')
  assert.match(mismatch, /pageMatch\.value\.hasProvider/)
  assert.ok(!/currentState|currentPage/.test(mismatch), '不得回落到栈顶状态')
})

/* ------------------------------------------------------------------ */
/* 2) 双语文案成对（命名清单见 brief Step 3）                          */
/* ------------------------------------------------------------------ */
console.log('\n== 2) 中英 locale 成对 ==')
const LOCALE_KEYS = [
  ...KEYS, 'actionApplyEditorDone', 'actionPageClosed', 'actionFillFormDone',
  'actionSelectAllVars', 'actionIgnoreVars', 'actionVarExists', 'actionVarInvalid',
  'actionConfirmCreateFirst', 'actionOpenMatchingOp', 'actionSqlMismatchConfirm',
  'actionSqlMismatchTitle', 'actionDraftAdded', 'actionDraftAddedPartial',
  'actionOpenSqlSettingsFailed', 'handoffNavigationFailed',
]
for (const f of ['src/locales/zh-CN/aiAssistant.ts', 'src/locales/en/aiAssistant.ts']) {
  const loc = read(f)
  for (const k of LOCALE_KEYS) {
    yes(loc.includes(`${k}:`), `${f} 有 ${k}`)
  }
}

/* ------------------------------------------------------------------ */
/* 3) R26：模板 AST 负向边界                                           */
/* ------------------------------------------------------------------ */
console.log('\n== 3) R26 bank_op 卡无 C8 确认 ==')
const elements = collectElements(descriptor.template.ast as never)
/** v-if / v-else-if 的分支条件（两者的 directive 名字不同，混用会静默漏掉分支）。 */
function branchCond(node: unknown): string {
  const d = directiveOf(node, 'if') ?? directiveOf(node, 'else-if')
  return normExpr(d?.exp?.content ?? '')
}
// bank_op 条件出现在多处（告警行/已填入行/动作条）：每一处都不得含确认按钮。
const bankBranches = elements.filter(({ node }) => branchCond(node).includes('isBankOpTarget'))
yes(bankBranches.length > 0, '存在 isBankOpTarget 分支')
const bankTexts = bankBranches.map(({ node }) => textOf(node))
yes(bankTexts.every((text) => !text.includes('actionConfirm')),
  'R26 负向：所有 bank_op 条件子树都不渲染 actionConfirm（update 卡同样不显示）')
yes(bankTexts.some((text) => text.includes('actionFillForm')),
  'bank_op 卡渲染「填入表单」')
const classicConfirm = elements.find(({ node }) =>
  branchCond(node).includes('showsServerConfirm')
  && textOf(node).includes('actionConfirm'))
yes(Boolean(classicConfirm), '经典卡确认按钮受 showsServerConfirm 驱动（update 卡保留）')
check('isBankOpTarget 只由 apply_target === bank_op 驱动', () =>
  assert.match(card, /const isBankOpTarget = computed\(\(\) => applyTarget\.value === 'bank_op'\)/))

/* ------------------------------------------------------------------ */
/* 4) 纯函数行为（真跑，不用字符串代替）                               */
/* ------------------------------------------------------------------ */
console.log('\n== 4) 纯函数行为 ==')
check('R26：bank_op update 卡不显示 C8，经典 C8 update 卡显示（负向区分）', () => {
  assert.equal(showsServerConfirm({ apply_target: 'bank_op', operation_id: 8 }), false)
  assert.equal(showsServerConfirm({ apply_target: 'bank_op', operation_id: null }), false)
  assert.equal(showsServerConfirm({ operation_id: 8 }), true)
  assert.equal(showsServerConfirm({ apply_target: 'example_editor', operation_id: 8 }), true)
})
check('cardIdentity(示例) 只带 project/api/example/page_token', () => {
  assert.deepEqual(
    cardIdentity({
      apply_target: 'example_editor', project_id: 1, api_id: 2, example_id: 3,
      page_token: 't', operation_id: 9, datasource_id: 8,
    }),
    { project_id: 1, api_id: 2, example_id: 3, page_token: 't' },
  )
})
check('cardIdentity(数据银行) 只带 project/datasource/operation/page_token', () => {
  assert.deepEqual(
    cardIdentity({
      apply_target: 'bank_op', project_id: 1, api_id: 2, example_id: 3,
      page_token: 't', operation_id: 9, datasource_id: 8,
    }),
    { project_id: 1, datasource_id: 8, operation_id: 9, page_token: 't' },
  )
})
check('pageTargetOf 只认两个合法目标', () => {
  assert.equal(pageTargetOf({ apply_target: 'example_editor' }), 'example_editor')
  assert.equal(pageTargetOf({ apply_target: 'bank_op' }), 'bank_op')
  assert.equal(pageTargetOf({ apply_target: 'other' as never }), null)
  assert.equal(pageTargetOf({}), null)
})
check('hydrate 跳过判据：bank_op 恒跳过，example 仅在匹配 provider 时跳过', () => {
  const editor = { apply_target: 'example_editor', project_id: 1, api_id: 2, example_id: 3, page_token: 't' }
  let seen: unknown = null
  assert.equal(shouldSkipPageHydrate(editor, (kind, identity) => {
    seen = { kind, identity }
    return true
  }), true)
  assert.deepEqual(seen, {
    kind: 'example_editor',
    identity: { project_id: 1, api_id: 2, example_id: 3, page_token: 't' },
  })
  assert.equal(shouldSkipPageHydrate(editor, () => false), false)
  assert.equal(shouldSkipPageHydrate({}, () => true), false)
  assert.equal(shouldSkipPageHydrate({ apply_target: 'other' as never }, () => true), false)
  assert.equal(shouldSkipPageHydrate({ apply_target: 'bank_op', operation_id: 9 },
    (kind, identity) => kind === 'bank_op' && identity.operation_id === 9), true)
})
check('F3 bank_op create/update 永不 preview，且不查询 provider', () => {
  let providerCalls = 0
  const matches = () => { providerCalls++; return false }
  // create 卡：example_id=null / operation_id=null → 经典 preview 必 400。
  assert.equal(shouldSkipPageHydrate(
    { apply_target: 'bank_op', example_id: null, operation_id: null }, matches), true)
  // update 卡：不带 grant → preview 恒 requires_grant。
  assert.equal(shouldSkipPageHydrate(
    { apply_target: 'bank_op', example_id: null, operation_id: 9 }, matches), true)
  assert.equal(providerCalls, 0, 'bank_op 不再经过 bridge.matchesCard（无 preview 决策）')
  // example_editor 页面关闭后必须补做；经典 C8 永远照旧。
  assert.equal(shouldSkipPageHydrate(
    { apply_target: 'example_editor', example_id: 3 }, () => false), false)
  assert.equal(shouldSkipPageHydrate({ example_id: 3 }, () => true), false)
})
check('F3 预览 banner：bank_op 恒不展示，经典 C8 / example 仍展示', () => {
  assert.equal(showsPreviewState({ kind: 'diff', apply_target: 'bank_op', operation_id: null }), false)
  assert.equal(showsPreviewState({ kind: 'diff', apply_target: 'bank_op', operation_id: 9 }), false)
  assert.equal(showsPreviewState({ kind: 'diff' }), true)
  assert.equal(showsPreviewState({ kind: 'diff', apply_target: 'example_editor' }), true)
  assert.equal(showsPreviewState({ kind: 'applied', apply_target: 'bank_op' }), false)
  assert.equal(showsPreviewState({ kind: 'applied' }), false)
})
check('F3 ActionCard retry 对非 example_editor 短路', () => {
  assert.match(card,
    /watch\(targetMatched, \(now, prev\) => \{\s*if \(applyTarget\.value !== 'example_editor'\) return/)
  assert.match(card, /const showPreviewState = computed\(\(\) => showsPreviewState\(props\.card\)\)/)
})

/* ------------------------------------------------------------------ */
/* 5) R19-a：assistant.ts hydrate 跳过 + C8 operation_id 回写          */
/* ------------------------------------------------------------------ */
console.log('\n== 5) store hydrate / applySqlCard ==')
check('hydrateActionCard 在 runHydrate 之前走跳过判据', () => {
  const body = bodyOf(store, 'function hydrateActionCard(')
  assert.ok(body.length > 0, '存在 hydrateActionCard')
  assert.match(body, /shouldSkipPageHydrate/)
  assert.match(body, /matchesCard/)
  assert.match(body,
    /if \(shouldSkipPageHydrate\(card, \(target, identity\) =>\s*useAssistantPageBridgeStore\(\)\.matchesCard\(target, identity\)\)\) \{/,
    '跳过判据必须是 if 的真实条件（false && … 不算接线）')
  assert.ok(body.indexOf('shouldSkipPageHydrate') < body.indexOf('runHydrate'),
    '跳过判据必须先于 runHydrate（provider 打开时不覆盖 before）')
  assert.match(body, /card\.hydrating = false/)
})
check('applySqlCard 成功后把响应 operation_id 写回卡片（分支内且在 return 前）', () => {
  const body = bodyOf(store, 'async function applySqlCard(')
  assert.ok(body.length > 0, '存在 applySqlCard')
  const blocks = ifBlocks(body).filter((b) => b.body.includes('card.operation_id = res.operation_id'))
  assert.equal(blocks.length, 1, '回写在且只在一个 if 块里')
  assert.equal(blocks[0]?.cond, 'res.operation_id != null',
    '条件必须是 res.operation_id != null（改成 && false / 常假会红）')
  const writeAt = body.indexOf('card.operation_id = res.operation_id')
  const returnAt = body.indexOf("return 'applied'")
  assert.ok(writeAt >= 0 && returnAt >= 0 && writeAt < returnAt,
    '回写必须在 return applied 之前（放到 return 后是死代码）')
})
check('operation_id 回写不破坏 create/update 语义（广播与撤销）', () => {
  const body = bodyOf(store, 'async function applySqlCard(')
  const writeAt = body.indexOf('card.operation_id = res.operation_id')
  const gateAt = body.indexOf('if (card.operation_id == null) {')
  assert.ok(writeAt >= 0, '回写存在')
  assert.ok(gateAt >= 0, 'create/update 广播 gate 存在')
  assert.ok(gateAt < writeAt, '广播 gate 必须先于回写（回写后 == null 恒假）')
  assert.match(body, /if \(card\.operation_id == null\) \{[\s\S]*card\.created_by_apply = true[\s\S]*emitAssistantApplied/)
  const undo = bodyOf(store, 'async function undoAction(')
  assert.match(undo, /!card\.created_by_apply/,
    '新建卡撤销必须广播（回写后不能用 operation_id 判 update）')
})
yes(/apply_target/.test(store), 'store 的 hydrate 跳过与 apply_target 卡片绑定')
yes(/shouldSkipPageHydrate/.test(match), '跳过判据由 assistantPageMatch 单一实现导出')

/* ------------------------------------------------------------------ */
/* 6) R50：bridge 导出与源码约束                                       */
/* ------------------------------------------------------------------ */
console.log('\n== 6) R50 bridge ==')
check('bridge 导出 WorkbenchNavigationResult 与 consumeNavigationResult', () => {
  assert.match(bridge, /export interface WorkbenchNavigationResult|export type WorkbenchNavigationResult/)
  assert.match(bridge, /export function consumeNavigationResult\(/)
  assert.match(bridge, /'ok'\s*\|\s*'blocked'\s*\|\s*'failed'/)
})
check('bridge 在 push resolve 后写一次性结果（不是 tick 0 快照）', () => {
  assert.match(bridge, /await workbenchNavigation\.push\(path\)/)
  assert.match(bridge, /router\.currentRoute\.value\.params\.id/)
  assert.ok(!/setTimeout\(\s*0\s*\)/.test(bridge), 'bridge 不得用 tick 0')
  assert.ok(!/route\.params\.id/.test(bridge.replace(/router\.currentRoute\.value\.params\.id/g, '')),
    '不得读取裸 route.params.id（tick 0 旧快照）')
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
