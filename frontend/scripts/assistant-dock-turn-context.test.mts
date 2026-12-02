/**
 * T3c / A2-2：dock 把「本轮上下文快照」贯穿 submit → plan → stream → 授权重放。
 *
 * 为什么需要静态守卫：这些接线是**位置性**的（快照必须在第一个 await 之前、
 * plan 与 send 必须读同一个变量、无快照分支不得重放）。store 侧守卫
 * （assistant-context-turn-snapshot.test.mts）只证明 send 内部正确；dock 若
 * 少传一处或就地改写快照，in-turn 漂移就会从另一条路径回来。
 *
 * 2026-11 审计 A 实测过两种「文本匹配守卫」的等价写法绕过：
 *   1. 在普通发送的 else 块顶部再写一次 `const turnContext = currentContext()`
 *      （块级遮蔽；旧守卫只要求「某处出现过快照」）；
 *   2. 无 replayOpts 分支写 `void store['send'](prev.content)`（旧守卫只找
 *      `store.send(` 字面量）。
 * 因此 1/8/9 三条改为 **TypeScript 编译器 API（真解析器）** 判作用域与引用：
 * 绑定计数、初始化表达式、首个 await 的相对位置、以及 store 别名上的
 * `.send` / `["send"]` / 解构 send 等调用形态。不再手写第二份词法器。
 *
 * 已知局限（回归绊线，不是沙箱）：不做符号解析——通过函数返回值、对象容器、
 * eval、`store[key]` 这类**非字面量**键的间接别名无法识别；它们若出现，
 * 需要拆成更小的纯函数或用运行时守卫补。注释声明抓的是形状，不是可证明
 * 的不变量。
 *
 * 跑法：cd frontend && node --experimental-strip-types \
 *   scripts/assistant-dock-turn-context.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const src = readFileSync(
  fileURLToPath(new URL('../src/components/assistant/AiAssistantDock.vue', import.meta.url)),
  'utf8',
)

let pass = 0
let fails = 0
function check(label: string, fn: () => void) {
  try { fn(); pass++; console.log(`✓ ${label}`) }
  catch (e) { fails++; console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`) }
}

// ---------------------------------------------------------------------------
// 文本块工具（只给 2–7 的「块内出现某段接线」断言用；作用域类断言走 AST）
// ---------------------------------------------------------------------------
function blockRangeAt(start: number): [number, number] {
  const open = src.indexOf('{', start)
  assert.notEqual(open, -1, '起点之后没有块')
  let depth = 0
  for (let i = open; i < src.length; i++) {
    if (src[i] === '{') depth++
    else if (src[i] === '}') {
      depth--
      if (depth === 0) return [open, i]
    }
  }
  throw new Error('块未闭合')
}
function blockFrom(marker: string, occurrence = 0): string {
  let start = -1
  for (let i = 0; i <= occurrence; i++) {
    start = src.indexOf(marker, start + 1)
    if (start < 0) throw new Error(`缺失接线：${marker}`)
  }
  const [open, end] = blockRangeAt(start)
  return src.slice(open, end + 1)
}

// ---------------------------------------------------------------------------
// TypeScript AST：Vue SFC 的 <script> 段就是合法 TS，交给真解析器
// ---------------------------------------------------------------------------
const scriptMatch = /<script\b[^>]*>([\s\S]*?)<\/script>/.exec(src)
assert.ok(scriptMatch, '找不到 <script> 段')
const script = scriptMatch![1]
const sf = ts.createSourceFile(
  'AiAssistantDock.script.ts', script, ts.ScriptTarget.Latest, true,
  ts.ScriptKind.TS,
)
// 语法错误时 AST 可能只解析出一半（绑定计数/作用域断言会假绿）：
// 直接拒绝，让守卫在「写坏源码」时响亮失败（build 也会拦，这里独立兜底）。
const parseErrors = (
  sf as unknown as { parseDiagnostics?: unknown[] }
).parseDiagnostics ?? []
assert.deepEqual(parseErrors, [], 'dock <script> 段有语法错误，AST 断言不可信')

function topLevelFunction(name: string): ts.FunctionDeclaration {
  const hit = sf.statements.find(
    (stmt): stmt is ts.FunctionDeclaration =>
      ts.isFunctionDeclaration(stmt) && stmt.name?.text === name,
  )
  assert.ok(hit, `找不到 ${name}()`)
  return hit!
}

function unwrap(node: ts.Expression | undefined): ts.Expression | undefined {
  let cur = node
  while (
    cur && (ts.isParenthesizedExpression(cur) || ts.isNonNullExpression(cur)
      || ts.isAsExpression(cur) || ts.isSatisfiesExpression(cur))
  ) cur = cur.expression
  return cur
}

function bindingNames(name: ts.BindingName, out: string[]): void {
  if (ts.isIdentifier(name)) { out.push(name.text); return }
  for (const element of name.elements) {
    if (ts.isBindingElement(element)) bindingNames(element.name, out)
  }
}

/** submit / onActionGrant 作用域内所有名为 target 的绑定（含参数/解构/catch）。 */
function bindingsNamedIn(root: ts.Node, target: string): ts.Node[] {
  const hits: ts.Node[] = []
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node)) {
      const names: string[] = []
      bindingNames(node.name, names)
      if (names.includes(target)) hits.push(node)
    } else if (ts.isParameter(node)) {
      const names: string[] = []
      bindingNames(node.name, names)
      if (names.includes(target)) hits.push(node)
    } else if (ts.isCatchClause(node) && node.variableDeclaration) {
      const names: string[] = []
      bindingNames(node.variableDeclaration.name, names)
      if (names.includes(target)) hits.push(node)
    } else if ((ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node))
        && node.name?.text === target) {
      hits.push(node.name)
    }
    ts.forEachChild(node, visit)
  }
  visit(root)
  return hits
}

/** submit 里唯一合法的 turnContext 绑定（否则直接抛——阻断后续断言）。 */
function snapshotDeclaration(): ts.VariableDeclaration {
  const submit = topLevelFunction('submit')
  const hits = bindingsNamedIn(submit, 'turnContext')
  assert.equal(
    hits.length, 1,
    `turnContext 绑定必须恰好一次（实际 ${hits.length} 处；块级遮蔽/重复声明即回归）`,
  )
  const decl = hits[0]
  assert.ok(ts.isVariableDeclaration(decl), '唯一绑定必须是变量声明')
  return decl
}

check('1 submit 入口在任何 await 之前取唯一 turnContext 快照', () => {
  const submit = topLevelFunction('submit')
  const decl = snapshotDeclaration()
  const init = unwrap(decl.initializer)
  assert.ok(init && ts.isCallExpression(init), '快照必须是冻结调用')
  const callee = init!.expression
  assert.ok(ts.isIdentifier(callee) && callee.text === 'freezeAssistantContext',
    '快照必须经 freezeAssistantContext（深冻结）')
  const arg0 = unwrap(init!.arguments[0])
  assert.ok(
    arg0 && ts.isCallExpression(arg0)
      && ts.isIdentifier(arg0.expression) && arg0.expression.text === 'currentContext',
    '快照参数必须是 currentContext()',
  )
  let firstAwait = Number.POSITIVE_INFINITY
  const findAwait = (node: ts.Node) => {
    if (ts.isAwaitExpression(node)) {
      firstAwait = Math.min(firstAwait, node.getStart(sf))
    }
    ts.forEachChild(node, findAwait)
  }
  findAwait(submit)
  assert.ok(Number.isFinite(firstAwait), 'submit 内没有 await？')
  assert.ok(decl.getStart(sf) < firstAwait,
    `快照出现在首个 await 之后（snapshot=${decl.getStart(sf)}, await=${firstAwait}）`)
})

check('2 planV2Task 的 project_id/context 使用 turnContext', () => {
  const planBlock = blockFrom('await planV2Task(')
  assert.match(planBlock, /project_id:\s*turnContext\.project_id/,
    'plan 未用 turnContext.project_id')
  assert.match(planBlock, /context:\s*\{\s*\.\.\.turnContext\s*\}/,
    'plan 未用 turnContext 作 context')
  assert.ok(!planBlock.includes('store.context'),
    'plan 块仍在重读 store.context（in-turn 漂移来源）')
})

check('3 导航分支 send 带 turnContext', () => {
  assert.ok(
    src.includes('store.send(text, selectedModelId.value, { turnContext })'),
    '导航分支 store.send 未带 turnContext',
  )
})

check('4 普通发送的 opts 带 turnContext（同一份快照）', () => {
  const sendBlock = blockFrom('const ok = await store.send(text, selectedModelId.value, {\n        ...requestOpts,')
  assert.match(sendBlock, /\bturnContext,/, '普通发送 opts 未带 turnContext')
})

check('5 replayOpts 保存 turnContext 快照', () => {
  const replayBlock = blockFrom('replayOpts.set(sent, {')
  assert.match(replayBlock, /\bturnContext,/, 'replayOpts 未保存 turnContext')
})

check('6 授权重放把 turnContext 带回 send', () => {
  const grantBlock = blockFrom('if (replay) {')
  assert.match(grantBlock, /turnContext:\s*replay\.turnContext/,
    '授权重放未带 replay.turnContext')
})

check('7 ReplayOpts 类型声明 turnContext 字段', () => {
  const typeBlock = blockFrom('type ReplayOpts = {')
  assert.match(typeBlock, /\bturnContext:/, 'ReplayOpts 类型缺 turnContext')
})

check('8 F1 dock 用 freezeAssistantContext 深冻结快照', () => {
  snapshotDeclaration()  // 复用同一处作用域判据，防止第二份实现漂移
  assert.match(src, /import \{[^}]*freezeAssistantContext/s,
    '未从 store 导入 freezeAssistantContext')
})

check('9 F3/H7 无 replayOpts：卡片项目兜底重放，无项目才提示重发', () => {
  const grant = topLevelFunction('onActionGrant')
  let ifReplay: ts.IfStatement | null = null
  const findIf = (node: ts.Node) => {
    if (
      ts.isIfStatement(node) && ts.isIdentifier(node.expression)
      && node.expression.text === 'replay' && node.elseStatement
    ) { ifReplay = node }
    ts.forEachChild(node, findIf)
  }
  findIf(grant)
  assert.ok(ifReplay, '找不到 if (replay) ... else 分支')
  const elseNode = (ifReplay as ts.IfStatement).elseStatement!
  assert.ok(ts.isBlock(elseNode), 'if (replay) 的 else 必须是块')

  // store 别名集合（含链式 const s = store; const t = s），修复点收敛。
  const aliases = new Set<string>(['store'])
  let grew = true
  while (grew) {
    grew = false
    const visit = (node: ts.Node) => {
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name)) {
        const init = unwrap(node.initializer)
        if (init && ts.isIdentifier(init) && aliases.has(init.text)
            && !aliases.has(node.name.text)) {
          aliases.add(node.name.text)
          grew = true
        }
      }
      ts.forEachChild(node, visit)
    }
    visit(grant)
  }
  // 从 store / 别名上取出的 send 函数也视作别名（const f = store.send）。
  const sendAliases = new Set<string>()
  const collectSendAliases = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node)) {
      const init = unwrap(node.initializer)
      if (init && isSendAccess(init)) {
        if (ts.isIdentifier(node.name)) sendAliases.add(node.name.text)
        const names: string[] = []
        bindingNames(node.name, names)
        if (names.length) sendAliases.add('send')
      }
    }
    ts.forEachChild(node, collectSendAliases)
  }
  collectSendAliases(grant)

  function isSendAccess(node: ts.Expression): boolean {
    if (ts.isPropertyAccessExpression(node) && node.name.text === 'send') {
      const base = unwrap(node.expression)
      return !!base && ts.isIdentifier(base) && aliases.has(base.text)
    }
    if (ts.isElementAccessExpression(node)) {
      const key = unwrap(node.argumentExpression)
      const literal = key && (
        (ts.isStringLiteral(key) && key.text === 'send')
        || (ts.isNoSubstitutionTemplateLiteral(key) && key.text === 'send')
      )
      const base = unwrap(node.expression)
      return !!literal && !!base && ts.isIdentifier(base)
    }
    return false
  }

  // H7：无 replayOpts 时允许「用卡片自带 project_id 构造兜底上下文」重放，
  // 但绝不允许从当前上下文（store.context / currentContext()）取项目。
  let fallbackName = ''
  const findFallback = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name)) {
      const init = unwrap(node.initializer)
      if (init && ts.isCallExpression(init)
          && ts.isIdentifier(init.expression)
          && init.expression.text === 'buildReplayFallbackContext') {
        const arg0 = unwrap(init.arguments[0])
        assert.ok(arg0 && ts.isIdentifier(arg0) && arg0.text === 'card',
          '兜底上下文必须只用卡片参数构造')
        fallbackName = node.name.text
      }
    }
    ts.forEachChild(node, findFallback)
  }
  findFallback(elseNode)
  assert.ok(fallbackName, 'else 分支缺少 buildReplayFallbackContext(card)')

  const currentContextRefs: string[] = []
  const findCurrent = (node: ts.Node) => {
    if (ts.isPropertyAccessExpression(node) && node.name.text === 'context') {
      const base = unwrap(node.expression)
      if (base && ts.isIdentifier(base) && aliases.has(base.text)) {
        currentContextRefs.push(`store.context @${node.getStart(sf)}`)
      }
    }
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)
        && node.expression.text === 'currentContext') {
      currentContextRefs.push(`currentContext() @${node.getStart(sf)}`)
    }
    ts.forEachChild(node, findCurrent)
  }
  findCurrent(elseNode)
  assert.deepEqual(currentContextRefs, [],
    `无 replayOpts 分支不得读当前上下文：${currentContextRefs.join('；')}`)

  const sends: ts.CallExpression[] = []
  const findSends = (node: ts.Node) => {
    if (ts.isCallExpression(node)) {
      const callee = unwrap(node.expression)
      if (callee && (isSendAccess(callee)
          || (ts.isIdentifier(callee) && sendAliases.has(callee.text)))) {
        sends.push(node)
      }
    }
    ts.forEachChild(node, findSends)
  }
  findSends(elseNode)
  assert.equal(sends.length, 1,
    `卡片兜底分支必须恰有一处 send（实际 ${sends.length}）；无项目的提示路径不得 send`)

  let guardRange: [number, number] | null = null
  const findGuard = (node: ts.Node) => {
    if (ts.isIfStatement(node) && ts.isIdentifier(node.expression)
        && node.expression.text === fallbackName) {
      guardRange = [node.thenStatement.getStart(sf), node.thenStatement.getEnd()]
    }
    ts.forEachChild(node, findGuard)
  }
  findGuard(elseNode)
  assert.ok(guardRange, `send 必须放在 if (${fallbackName}) 守卫内`)
  const send = sends[0]!
  assert.ok(
    send.getStart(sf) >= guardRange![0] && send.getEnd() <= guardRange![1],
    'send 必须在「卡片项目存在」的分支内（无项目时不得 send）',
  )
  const sendOpts = send.arguments[2]
  assert.ok(sendOpts && ts.isObjectLiteralExpression(sendOpts),
    'send 第三参必须是对象字面量')
  const turnProps = sendOpts.properties.filter((prop) =>
    ts.isPropertyAssignment(prop) && ts.isIdentifier(prop.name)
    && prop.name.text === 'turnContext')
  assert.equal(turnProps.length, 1, 'send opts 必须带 turnContext')
  const turnValue = unwrap(
    (turnProps[0] as ts.PropertyAssignment).initializer)
  assert.ok(turnValue && ts.isIdentifier(turnValue)
    && turnValue.text === fallbackName,
    'turnContext 必须来自卡片兜底上下文（不得用当前上下文）')

  let askedResend = false
  const findResend = (node: ts.Node) => {
    if (
      ts.isCallExpression(node) && ts.isIdentifier(node.expression)
      && node.expression.text === 't'
    ) {
      const first = unwrap(node.arguments[0])
      if (first && ts.isStringLiteral(first)
          && first.text === 'aiAssistant.replayContextExpired') askedResend = true
    }
    ts.forEachChild(node, findResend)
  }
  findResend(elseNode)
  assert.ok(askedResend, '缺快照时没有提示用户重新发送（replayContextExpired）')
})

check('10 F3 提示 key 中英双语都存在', () => {
  for (const loc of ['zh-CN', 'en']) {
    const text = readFileSync(fileURLToPath(new URL(
      `../src/locales/${loc}/aiAssistant.ts`, import.meta.url)), 'utf8')
    assert.ok(text.includes('replayContextExpired:'),
      `${loc} 缺 replayContextExpired`)
  }
})

console.log(`\n${pass} passed, ${fails} failed`)
process.exitCode = fails === 0 ? 0 : 1
