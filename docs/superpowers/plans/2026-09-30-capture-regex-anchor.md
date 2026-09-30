# 捕获正则的边界与消歧 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 让拖选推导出的正则不再丢字符、不再过度捕获、不再一个值里命中多处，并给用户「容错 / 精确」显式切换。

**架构：** 改造 `frontend/src/utils/pickRule.ts` 的 `deriveSubstringRegex`（四步：算 run → 算锚 → 拼 `^…(…)…$` → 自检），新增两个纯函数 `sameClassRun` / `verifyDerived`。`frontend/src/utils/captureTargets.ts` 新增 `testNoteStale`（D4）与 `literalInPattern`（D5）。`PickableBodyBox.vue` 接模式切换，`BankOpDialog.vue` 接陈旧提示，`step_runner.py` 的 `test_jsonpath` 回 `hint` 字段。

**技术栈：** Vue 3 + TypeScript（前端测试是 Node 直跑 `.mts`，无 jsdom）、FastAPI + SQLAlchemy + Python `re`（后端）。

**规格：** `docs/superpowers/specs/2026-09-30-capture-regex-anchor-design.md`

---

## 文件结构

| 文件 | 职责 | 本次动作 |
|---|---|---|
| `frontend/src/utils/pickRule.ts` | 选段 → 正则的纯函数推导 | 改：`deriveSubstringRegex` 加 `mode`；新增 `sameClassRun`、`verifyDerived` |
| `frontend/src/utils/captureTargets.ts` | 应用闸 + note 条呈现的纯函数 | 新增 `testNoteStale`、`literalInPattern` |
| `frontend/src/components/common/PickableBodyBox.vue` | 拖选推导的 note 条与应用闸 | 加「容错/精确」切换、接自检失败原因 |
| `frontend/src/components/workbench/BankOpDialog.vue` | 变量表行 + 测试结论 | 接 `testNoteStale` 转灰 |
| `backend/app/services/step_runner.py` | `apply_capture_regex` / `capture_values` / `test_jsonpath` | 只给 `test_jsonpath` 加 `hint` |
| `frontend/scripts/pick-rule.test.mts` | 推导规则的钉死测试 | 改 24 条断言 + 新增自检用例 |
| `frontend/scripts/capture-targets.test.mts` | 闸门与呈现的钉死测试 | 新增两个纯函数的断言 |
| `backend/tests/test_bank_capture_regex.py` | 捕获正则的后端测试 | 新增 `hint` 断言 + 存量文案不变断言 |
| `docs/superpowers/specs/2026-09-29-op-edit-dialog-design.md` | §4.2.2 推导规则原文 | 加一行指向新规格 |
| `docs/user-manual.md` | 用户手册 | 补容错/精确、已知限制、陈旧结论 |

**不新建文件** —— 规格 §4 的 13 条变更全部落在既有文件里，职责边界已经清楚，再拆文件只会让「一条推导链」散到两个模块。

---

## 任务 1：`sameClassRun` —— 算捕获组的连续同类段

**文件：**
- 修改：`frontend/src/utils/pickRule.ts`（在 `charClassFor` 之后插入）
- 测试：`frontend/scripts/pick-rule.test.mts`

- [ ] **步骤 1：编写失败的测试**

追加到 `pick-rule.test.mts` 末尾：

```ts
// ============================================================================
// sameClassRun：捕获组的连续同类段（规格 §3.2 第一步）
// ============================================================================
{
  const sr = (v: string, s: string, from = 0): [number, number] | null => {
    const r = sameClassRun(v, v.indexOf(s, from))
    return r ? [r.start, r.end] : null
  }
  // 纯字母数字：向两侧吞到非同类为止
  eq(sr('viewer1', 'iewer1'), [0, 7], '向左吞掉 v')
  eq(sr('a viewer1 b', 'viewer1'), [2, 9], '两侧被非同类挡住')
  eq(sr('xabc', 'b'), [1, 4], '向右吞到末尾')
  // 第二类分支：谓词含 _ - . =
  eq(sr('k=ab_c', 'b'), [2, 5], '含 = 的上下文里同类含 _')
  // 兜底分支：S 不是任何形状 → 不吞并
  eq(sr('xxa+b', 'a+b'), [2, 5], '兜底分支不吞并，边界=选段本身')
  // 边界
  eq(sameClassRun('abc', 99), null, '起点越界 → null')
  eq(sameClassRun('abc', -1), null, '负起点 → null')
  eq(sameClassRun('abc', 1.5), null, '非整数起点 → null')
}
```

并在文件顶部的 import 里加上 `sameClassRun`。

- [ ] **步骤 2：运行测试验证失败**

运行：`cd frontend && npm test 2>&1 | grep -A3 "sameClassRun\|SyntaxError"`
预期：FAIL —— `sameClassRun` 未导出，import 抛 `SyntaxError`。

- [ ] **步骤 3：编写最少实现代码**

在 `pickRule.ts` 的 `charClassFor` 之后插入：

```ts
/**
 * 捕获组的**连续同类段**：从 `selStart` 向两侧吞掉紧邻的同类字符。
 *
 * 返回 `[start, end)`（即 `[selStart, selStart + selected.length)` 的同类扩张），
 * 或 null（起点非法）。
 *
 * ### 为什么必须连续，不能是「并集」
 *
 * 「向两侧吞」实现成两个独立的 while 循环时，会产生**跨过非同类字符**的跨度：
 * `V = 'v_iewer1'`、`S = 'iewer1'`、`selStart = 1` 展开左边界得 `v`，
 * 拼出的段是 `v_iewer1` —— 中间的 `_` 从没被检查过。字符类 `[A-Za-z0-9]+`
 * 永远匹配不上它，于是产出的正则零命中，而用户看到的是「框得好好的却推不出来」。
 * 吞并后必须**整段同类**，这是自检（`verifyDerived`）能通过的前提。
 *
 * 判据必须逐字对齐 `charClassFor` 的三个分支 —— 那边是唯一真源，
 * 改那边等于改本函数的前提。
 */
export function sameClassRun(
  value: string, selStart: number, selected: string,
): { start: number; end: number } | null {
  if (!selected) return null
  if (!Number.isInteger(selStart) || selStart < 0) return null
  if (selStart + selected.length > value.length) return null
  if (value.slice(selStart, selStart + selected.length) !== selected) return null
  let cls: RegExp | null
  if (/^[A-Za-z0-9]+$/.test(selected)) cls = /[A-Za-z0-9]/
  else if (/^[\w\-=.]+$/.test(selected)) cls = /[A-Za-z0-9_\-.=]/
  else cls = null
  if (!cls) {
    // 兜底分支：S 已被 escapeLiteral 逐字转义，没有「类」的概念，不吞并。
    return { start: selStart, end: selStart + selected.length }
  }
  let start = selStart
  let end = selStart + selected.length
  while (start > 0 && cls.test(value[start - 1])) start -= 1
  while (end < value.length && cls.test(value[end])) end += 1
  return { start, end }
}
```

- [ ] **步骤 4：运行测试验证通过**

运行：`cd frontend && npm test 2>&1 | tail -20`
预期：PASS，零失败。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/utils/pickRule.ts frontend/scripts/pick-rule.test.mts
git commit -m "feat(pick-rule): sameClassRun 算捕获组的连续同类段"
```

---

## 任务 2：`deriveSubstringRegex` 加 `mode` 与首尾锚

**文件：**
- 修改：`frontend/src/utils/pickRule.ts:288-305`
- 测试：`frontend/scripts/pick-rule.test.mts`（改写 24 条断言中的 `deriveSubstringRegex` 部分）

- [ ] **步骤 1：改写断言为新形态（先让它红）**

把 `pick-rule.test.mts` 里 `deriveSubstringRegex` 的断言整段替换为：

```ts
// escapeLiteral / deriveSubstringRegex：任务 11 的推导（规格 §4.2.2 + 新规格 §3.2）
// 新形态：`^ + 前锚 + (组内) + 后锚 + $`，组内按 mode 取「同类段字符类」或「选段字面量」。

// ---- 容错（默认，与存量同语义）----
{
  // 用户 2026-09-30 报的场景：viewer1 里框 iewer1，开头的 v 被吞掉
  const v = 'viewer1'
  const got = deriveSubstringRegex(v, v.indexOf('iewer1'), 'iewer1')
  eq(got?.regex, '^([A-Za-z0-9]+)$', 'D1：同类段把开头的 v 一起包进组')
  eq(got?.expected, 'viewer1', '期望捕获值 = 同类段')
  eq(got?.mode, 'shape', '默认是容错')
  eq(got?.prefix, '', '锚的原文（空前缀）')
  eq(got?.suffix, '', '锚的原文（空后缀）')
}
{
  // 用户指定的目标形状（§3.3 JWT 行）
  const v = 'Bearer eyJhbGciOi.J9.abc'
  const got = deriveSubstringRegex(v, v.indexOf('eyJ'), 'eyJhbGciOi.J9.abc')
  eq(got?.regex, '^Bearer\\s+([\\w\\-\\.=]+)$', 'JWT：前锚 + 字符类 + 首尾锚')
  eq(got?.expected, 'eyJhbGciOi.J9.abc', 'JWT 本体')
}
{
  // D3 原例 2：修复前捕获 user（过度捕获）
  const v = 'user-abc123'
  const got = deriveSubstringRegex(v, v.indexOf('abc123'), 'abc123')
  eq(got?.regex, '^user-([A-Za-z0-9]+)$', 'D3：分隔符让后锚生效，不再过度捕获')
  eq(got?.expected, 'abc123', 'D3 修好')
}
{
  // 元字符必须转义，否则静默误命中
  const v = 'a.b(c)*'
  const got = deriveSubstringRegex(v, 2, 'b')
  eq(got?.regex, '^a\\.([A-Za-z0-9]+)\\(c\\)\\*$', '元字符全部转义成字面量锚')
  eq(got?.prefix, 'a.', '锚的原文不转义（供用户核对）')
  eq(got?.suffix, '(c)*', '后锚的原文')
}
{
  // 空白折叠成 \s+（token 每次都变，逐字锁死空白必然对不上）
  eq(deriveSubstringRegex('ab  cd', 4, 'cd')?.regex, '^ab\\s+([A-Za-z0-9]+)$', '两个转义空格折叠成一个')
  eq(deriveSubstringRegex('a\\  b', 4, 'b')?.regex, '^a\\\\\\s+([A-Za-z0-9]+)$', '字面反斜杠后的空白照样折叠')
  eq(new RegExp(deriveSubstringRegex('a\\  b', 4, 'b')!.regex).exec('a\\  b')?.[1], 'b', '折叠后仍能抠回选段')
}
{
  const v = 'xx abc yy'
  const d = deriveSubstringRegex(v, v.indexOf('abc'), 'abc')
  eq(d?.regex, '^xx\\s+([A-Za-z0-9]+)\\s+yy$', '两侧锚都在')
  eq(d?.expected, 'abc', '分隔符两侧的同类段')
}
{
  // 下划线：存量行为不许回归
  const v = 'v_iewer1'
  eq(deriveSubstringRegex(v, 2, 'iewer1')?.regex, '^v_([A-Za-z0-9]+)$', '下划线是同类段边界，存量行为不变')
}

// ---- 精确（新增）----
{
  const v = 'AV123IBV123I'
  const d = deriveSubstringRegex(v, 0, 'AV123', 'literal')
  eq(d?.regex, '^(AV123)IBV123I$', '精确：组内是选段的字面量，边界取选段')
  eq(d?.expected, 'AV123', '精确的期望值就是框选的那段')
  eq(d?.mode, 'literal', 'mode 透传')
}
eq(new RegExp('^(AV123)IBV123I$').exec('AV123IBV123I')?.[1], 'AV123', '连写数据只命中一处')

// ---- 返回 null 的五种（不许抛）----
eq(deriveSubstringRegex('abc', 0, ''), null, '空选段 → null')
eq(deriveSubstringRegex('abc', 5, 'x'), null, '起点越界 → null')
eq(deriveSubstringRegex('abc', -1, 'a'), null, '负起点 → null')
eq(deriveSubstringRegex('abcdef', 1, 'x'), null, '选段与 V 对不上（错一格）→ null')
eq(deriveSubstringRegex('abc', 0.5, 'ab'), null, '非整数起点 → null')
```

- [ ] **步骤 2：运行测试验证失败**

运行：`cd frontend && npm test 2>&1 | grep -c "not ok\|FAIL"`
预期：大量 FAIL —— 旧实现没有 `mode`、没有 `^`/`$`、`expected`/`suffix` 是 `undefined`。

- [ ] **步骤 3：改写实现**

把 `pickRule.ts` 的 `deriveSubstringRegex` 整个函数（含它上面那段 §4.2.2 的 docstring）替换为：

```ts
/** 推导模式：捕获组里放什么。 */
export type DeriveMode = 'shape' | 'literal'

/** 推导产物。`prefix`/`suffix` 是**锚的原文**（未转义，供 note 条核对）。 */
export interface DerivedRegex {
  prefix: string
  suffix: string
  regex: string
  /** 自检的期望捕获值：容错 = 同类段，精确 = 选段本身 */
  expected: string
  mode: DeriveMode
}

/**
 * §4.2.2 + 新规格 §3.2：原值 `V` + 选中子串 `S` → 推导正则。
 *
 *     容错 shape  : a = 同类段起点, b = 同类段终点
 *     精确 literal: a = selStart,      b = selStart + |S|
 *     regex = '^' + fold(escape(V[0:a])) + '(' + 组内 + ')'
 *             + fold(escape(V[b:])) + '$'
 *     组内：shape = charClassFor(V[a:b])，literal = fold(escape(V[a:b]))
 *
 * 三个设计点（都有测试钉着，别顺手改）：
 * - **`^` / `$` 总是补**。它们的作用不是「更精确」，而是**保证一个值里只可能
 *   命中一处** —— 新规格 §2 的 D2 就是靠它解决的（`AV123IBV123I` 上
 *   `v([A-Za-z0-9]+)` 本会命中两处）。
 * - **连续空白折叠成 `\s+`**。token 每次请求都可能变（JWT、时间戳），
 *   逐字锁死空白必然对不上。折叠要认 `\ ` 是**一个**空白单元，见实现里的注释。
 * - **不加 flags**。消费方是后端 Python `re`，前端也不加 `u`（转义空格在 `u` 下非法）。
 *
 * 返回 null 的五种情况（调用方据此放弃推导 —— 宁可不给，也不给错的）：
 *  空选段 / 起点越界 / 非整数起点 / 负起点 / `V[selStart : selStart+|S|] !== S`。
 */
export function deriveSubstringRegex(
  value: string, selStart: number, selected: string, mode: DeriveMode = 'shape',
): DerivedRegex | null {
  if (!selected) return null
  if (!Number.isInteger(selStart) || selStart < 0) return null
  if (selStart + selected.length > value.length) return null
  // 坐标系自检：选段必须**真的是** V 在 selStart 处的那一段。
  // 这条断言是给「偏移换算错了一格」兜底的 —— 换算错一位时前锚会错、
  // 正则会静默不匹配，而用户完全看不出是哪一环坏了。
  if (value.slice(selStart, selStart + selected.length) !== selected) return null
  let a = selStart
  let b = selStart + selected.length
  if (mode === 'shape') {
    const run = sameClassRun(value, selStart, selected)
    if (!run) return null
    a = run.start
    b = run.end
  }
  const prefix = value.slice(0, a)
  const suffix = value.slice(b)
  // 折叠必须**认得**转义空格 `\ ` 是一个空白单元：先 escape 再按 `\s+` 折叠会
  // 被转义插进来的反斜杠劈开 —— `ab  cd` 会变成 `ab\s+\s+\s+cd`（三个 \s+）。
  // 所以用 `(?:\\ |\s)+`：交替匹配「转义空格」与「未转义的空白（Tab/换行）」
  // 组成的整个连续段，整段换成一个 `\s+`。
  const fold = (s: string): string => escapeLiteral(s).replace(/(?:\\ |\s)+/g, '\\s+')
  const inner = mode === 'shape'
    ? charClassFor(value.slice(a, b))
    : fold(value.slice(a, b))
  const regex = '^' + fold(prefix) + '(' + inner + ')' + fold(suffix) + '$'
  return { prefix, suffix, regex, expected: value.slice(a, b), mode }
}
```

同时把文件顶部那段 `§4.2.2` 的 docstring 换成指向新规格的一句话：

```ts
/** §4.2.2 的推导规则**已由 `2026-09-30-capture-regex-anchor-design.md` §3.2 取代**
 * （加了首尾锚、同类段吞并与容错/精确两种模式）。原规则是
 * `escape(prefix) + '(' + charClass(S) + ')'`，prefix 在捕获组外因而永不进值。
 */
```

- [ ] **步骤 4：运行测试验证通过**

运行：`cd frontend && npm test 2>&1 | tail -20`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/utils/pickRule.ts frontend/scripts/pick-rule.test.mts
git commit -m "feat(pick-rule): 推导加首尾锚 + 同类段吞并 + 容错/精确两模式"
```

---

## 任务 3：`verifyDerived` —— 不可绕过的自检

**文件：**
- 修改：`frontend/src/utils/pickRule.ts`（追加到 `deriveSubstringRegex` 之后）
- 测试：`frontend/scripts/pick-rule.test.mts`

- [ ] **步骤 1：编写失败的测试**

```ts
// ============================================================================
// verifyDerived：推导后自检（规格 §3.2 第四步）—— 不可绕过的闸
// ============================================================================
{
  const v = 'user-abc123'
  const d = deriveSubstringRegex(v, v.indexOf('abc123'), 'abc123')!
  eq(verifyDerived(v, d).ok, true, '正常推导自检通过')
}
{
  // 篡改模式让它过度捕获 → 必须拦下
  const bad = { prefix: '', suffix: '', regex: '^user-([A-Za-z0-9]+)$', expected: 'abc123', mode: 'shape' as const }
  const r = verifyDerived('user-abc123EXTRA', bad)
  eq(r.ok, false, '捕获值 ≠ 期望值 → 拦下')
  eq(r.ok === false ? r.actual : '', 'abc123EXTRA', '把实际捕获值摆出来')
  eq(r.ok === false ? r.reason.includes('abc123EXTRA') : false, true, '原因里点出实际值')
}
{
  eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '^zzz([A-Za-z0-9]+)$', expected: 'abc', mode: 'shape' }).ok,
     false, '零命中 → 拦下')
  eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '^(', expected: 'abc', mode: 'shape' }).ok,
     false, '编译失败 → 拦下')
  eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '^([A-Za-z0-9]+)$', expected: 'abc', mode: 'shape' }).ok,
     true, '最小可用模式通过')
}
```

- [ ] **步骤 2：运行测试验证失败**

运行：`cd frontend && npm test 2>&1 | grep -c FAIL`
预期：FAIL —— `verifyDerived` 未导出。

- [ ] **步骤 3：编写最少实现代码**

```ts
/** 自检结论。`ok:false` 时 `reason` 是面向用户的中文原因（可直接显示）。 */
export type VerifyOutcome =
  | { ok: true }
  | { ok: false; reason: string; actual: string }

/**
 * 推导完当场在 JS 里回跑一遍，捕获值必须**逐字等于** `expected`。
 *
 * 这是新规格 §3.2 第四步，也是「新规格 §2 的 D3」唯一的防线：
 * 「应用」闸 `applyGateOpen` 只判 `tested && ok`，**从不比对捕获值**，
 * 所以一条过度捕获的「猜的」正则本来会一路绿灯写进 `capture_rules`。
 *
 * 为什么在 JS 里跑而不是发后端：推导发生在拖选那一刻，后端求值要走
 * `test_jsonpath`（要 projectId、要试运行结果），拖选时未必有 —— 拿不到
 * 就等于没有闸。自检只认「这条正则能不能在它自己声称的那个值上抠出它承诺的
 * 那段」，不需要任何外部输入。
 *
 * 抛异常一律算**没过**（`ok:false`）：测不成的闸门必须关着。
 */
export function verifyDerived(value: string, d: DerivedRegex): VerifyOutcome {
  let rx: RegExp
  try {
    // 不加 flags：消费方是后端 Python `re`（无 flags），加了会让「测过」与
    // 「真跑」不是一回事。
    rx = new RegExp(d.regex)
  } catch {
    return { ok: false, reason: '推出的正则语法不对，无法验证，已放弃推导', actual: '' }
  }
  let m: RegExpExecArray | null
  try {
    m = rx.exec(value)
  } catch {
    return { ok: false, reason: '推出的正则嵌套层数过深，无法验证，已放弃推导', actual: '' }
  }
  if (m === null) {
    return { ok: false, reason: '推出的正则匹配不上这个值，已放弃推导；请重新框选或手写正则', actual: '' }
  }
  const got = m.length > 1 ? m[1] : m[0]
  if (got !== d.expected) {
    return {
      ok: false,
      reason: `推出的正则抠出来的不是框选的那段（实际「${got}」），已放弃推导；`
        + '请重新框选或改用精确模式',
      actual: got,
    }
  }
  return { ok: true }
}
```

- [ ] **步骤 4：运行测试验证通过**

运行：`cd frontend && npm test 2>&1 | tail -20`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/utils/pickRule.ts frontend/scripts/pick-rule.test.mts
git commit -m "feat(pick-rule): verifyDerived 拦下过度捕获的推导结果"
```

---

## 任务 4：`testNoteStale` 与 `literalInPattern`

**文件：**
- 修改：`frontend/src/utils/captureTargets.ts`（追加到 `ruleTestNote` 之后）
- 测试：`frontend/scripts/capture-targets.test.mts`

- [ ] **步骤 1：编写失败的测试**

```ts
// ============================================================================
// testNoteStale：测试结论是否已过期（规格 §3.5 / D4）
// ============================================================================
{
  const cur = { path: '$.rows[0].username', regex: 'v([A-Za-z0-9]+)' }
  eq(testNoteStale(undefined, cur), false, '没测过 → 不是「过期」')
  eq(testNoteStale({ path: cur.path, regex: cur.regex }, cur), false, '路径正则都没动 → 不过期')
  eq(testNoteStale({ path: '$.rows[0].id', regex: cur.regex }, cur), true, '路径改了 → 过期')
  eq(testNoteStale({ path: cur.path, regex: 'v([A-Za-z0-9]+¡)' }, cur), true, '正则改了 → 过期')
  eq(testNoteStale({ path: cur.path, regex: '' }, cur), true, '正则被清空 → 过期')
  eq(testNoteStale({ path: '', regex: '' }, { path: '', regex: '' }), false, '只填正則模式：两个都空不算改动')
}

// ============================================================================
// literalInPattern：零命中诊断（规格 §3.6 / D5）
// ============================================================================
{
  eq(literalInPattern('v([A-Za-z0-9]+¡)', 'viewer1'), '¡', 'D5：点出数据里没有的那个字面量')
  eq(literalInPattern('^tok(en)$', 'token'), null, '字面量都在 → 不诊断')
  eq(literalInPattern('[A-Za-z0-9]+', 'viewer1'), null, '抽不出字面量 → 不诊断')
  eq(literalInPattern('name', '用户名'), 'name', '非 ASCII 数据也能诊断（不能只认 ASCII）')
  eq(literalInPattern('a.b', 'axb'), null, '. 是元字符，不算字面量')
  eq(literalInPattern('a\\.b', 'a.b'), 'a\\.b'.replace(/\\(.)/g, '$1'), '转义序列要还原成真字符再找')
  eq(literalInPattern('(a|b)', 'a'), null, '分支里的字面量不做诊断（会频繁误报）')
}
```

- [ ] **步骤 2：运行测试验证失败**

运行：`cd frontend && npm test 2>&1 | grep -c FAIL`
预期：FAIL —— 两个函数都未导出。

- [ ] **步骤 3：编写最少实现代码**

追加到 `captureTargets.ts`：

```ts
/** 变量表一行当前的路径/正则（判「测试结论是否过期」用）。 */
export interface CurrentRuleTarget {
  path: string
  regex: string
}

/** 一次测试结论里被快照下来的目标。 */
export interface TestedTarget {
  path: string
  regex: string
}

/**
 * 测试结论是否已**过期**（规格 §3.5 / D4）。
 *
 * 缺陷本体：`BankOpDialog.vue` 的 note 条渲染的是 `testState[uid].regex` ——
 * **上次测试时的快照**，而 `testState` 只在 `clearRun()`（换试运行样例）时清空。
 * 改 `v-model="r.regex"` 不会让它失效，于是上一轮的绿色「命中 1 个」会一直
 * 替**当前**这条从没测过的正则背书（实测截图：输入框是
 * `v([A-Za-z0-9]+¡)`，绿标下写的是 `v([A-Za-z0-9]+)`）。
 *
 * 判据只有一处（组件层挂不了 CI 测试，同 `applyGateOpen` 的理由）。
 * 过期**不清空**旧结论 —— 用户要看到「上次测出 1 个」这个事实，
 * 只是不许它继续代表当前正则。
 */
export function testNoteStale(
  tested: TestedTarget | undefined, current: CurrentRuleTarget,
): boolean {
  if (!tested) return false
  return tested.path !== current.path || tested.regex !== current.regex
}

/** 正则元字符（含反斜杠转义序列的引导符）。 */
const REGEX_META = new Set([
  '.', '*', '+', '?', '^', '$', '{', '}', '(', ')', '[', ']', '|', '\\', '/',
])

/** 模式里**最长的**一段字面量，且它不在 `text` 里；没有则 null。 */
export function literalInPattern(pattern: string, text: string): string | null {
  const lits: string[] = []
  let cur = ''
  for (let i = 0; i < pattern.length; i += 1) {
    const ch = pattern[i]
    if (ch === '\\' && i + 1 < pattern.length) {
      // 转义序列：反斜杠不是内容，下一个字符才是
      cur += pattern[i + 1]
      i += 1
      continue
    }
    if (REGEX_META.has(ch)) {
      if (cur) lits.push(cur)
      cur = ''
      continue
    }
    cur += ch
  }
  if (cur) lits.push(cur)
  // 只取最长的那段做诊断：它是最不可能「碰巧不在数据里」的一段，
  // 误报率最低。
  const longest = lits.sort((a, b) => b.length - a.length)[0]
  if (!longest) return null
  return text.includes(longest) ? null : longest
}
```

- [ ] **步骤 4：运行测试验证通过**

运行：`cd frontend && npm test 2>&1 | tail -20`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/utils/captureTargets.ts frontend/scripts/capture-targets.test.mts
git commit -m "feat(capture-targets): testNoteStale 判陈旧结论 + literalInPattern 零命中诊断"
```

---

## 任务 5：`PickableBodyBox.vue` 接模式切换与自检

**文件：**
- 修改：`frontend/src/components/common/PickableBodyBox.vue`（模板 78-95、导入 111、`pickRange` 735-760）
- 测试：`frontend/scripts/capture-targets.test.mts`（源码形状断言，沿用该文件已有的 `has(body(x), ...)` 手法）

- [ ] **步骤 1：编写失败的测试**

```ts
// PickableBodyBox：模式切换必须复位应用闸（规格 §3.4）
{
  const pbb = read('src/components/common/PickableBodyBox.vue')
  has(body(pbb, 'function applyPending'), 'verifyDerived(', '① 应用前跑自检')
  has(body(pbb, 'function applyPending'), "gate = { tested: false, ok: false }", '② 自检失败就复位闸门')
  has(body(pbb, 'function applyPending'), 'deriveFail.value =', '③ 自检失败给出中文原因')
  has(pbb, 'v-model="pending.mode"', '④ note 条上有容错/精确切换')
  has(body(pbb, 'function switchMode'), "gate = { tested: false, ok: false }", '⑤ 切换模式复位闸门（不许拿旧绿灯放行新正则）')
}
```

- [ ] **步骤 2：运行测试验证失败**

运行：`cd frontend && npm test 2>&1 | grep -c FAIL`
预期：FAIL —— `verifyDerived` 未被调用、`switchMode` 不存在。

- [ ] **步骤 3：接线**

3a. 导入加上 `verifyDerived`、`type DeriveMode`。

3b. `pending` 对象加 `mode: DeriveMode` 字段（默认 `'shape'`）。

3c. 在 `pickRange` 里算完 `derived` 之后、`emit` 之前，把 `mode` 传进去，并把 `derived.prefix`/`derived.suffix` 一起带上。

3d. 新增 `switchMode`：

```ts
/** 切「容错 / 精确」。换出来的正则**没测过**，闸门必须复位（规格 §3.4）。 */
function switchMode(m: DeriveMode): void {
  const p = pending.value
  if (!p || p.mode === m) return
  p.mode = m
  // 重新推导：pending.detail 里存的是原始选段，用它重算两种模式的产物
  const d = deriveSubstringRegex(p.detail.source, p.detail.selStart, p.detail.selected, m)
  if (!d) {
    deriveFail.value = '这个选段推不出正则；可改为框住整个值，或直接点该值整值回填'
    return
  }
  p.detail = { ...p.detail, regex: d.regex }
  // 不可绕过：换模式 = 换一条正则，而这条**没测过**
  p.gate = { tested: false, ok: false }
  p.testedHits = 0
  p.testMsg = '模式已切换，请重新测试这条正则'
}
```

3e. `applyPending` 里在 `applyGateOpen` 之前插自检：

```ts
function applyPending(): void {
  const p = pending.value
  if (!p) return
  if (p.scope !== 'document' && p.detail.source) {
    const d = deriveSubstringRegex(
      p.detail.source, p.detail.selStart, p.detail.selected, p.mode,
    )
    const v = d ? verifyDerived(p.detail.source, d) : { ok: false as const, reason: '选段已失效，请重新框选', actual: '' }
    if (!v.ok) {
      deriveFail.value = v.reason
      return
    }
  }
  if (!applyGateOpen(p.gate)) {
    deriveFail.value = '这条正则还没测过（或没命中），先点「测试」通过后再应用'
    return
  }
  emit('pick-range', { ...p.detail, testedHits: p.testedHits })
  pending.value = null
  deriveFail.value = null
}
```

3f. 模板 note 条上加切换（放在「推导正则」那行之后、「猜的」标记之前）：

```html
<span v-if="!isDocumentPending" class="pbb-modes">
  <button
    type="button" class="cc-link" :class="{ 'is-on': pending.mode === 'shape' }"
    @click.stop="switchMode('shape')"
  >容错</button>
  <button
    type="button" class="cc-link" :class="{ 'is-on': pending.mode === 'literal' }"
    title="精确：组内逐字锁死你框的那段。值固定时用它；连写无分隔符的数据只能用它"
    @click.stop="switchMode('literal')"
  >精确</button>
</span>
```

- [ ] **步骤 4：运行测试与类型检查**

运行：`cd frontend && npm test 2>&1 | tail -20 && ./node_modules/.bin/vue-tsc --noEmit`
预期：测试 PASS，`vue-tsc` 零错误。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/common/PickableBodyBox.vue frontend/scripts/capture-targets.test.mts
git commit -m "feat(PickableBodyBox): note 条加容错/精确切换，应用前跑自检"
```

---

## 任务 6：`BankOpDialog.vue` 接陈旧提示

**文件：**
- 修改：`frontend/src/components/workbench/BankOpDialog.vue`（导入 688、模板 437-451）
- 测试：`frontend/scripts/capture-targets.test.mts`

- [ ] **步骤 1：编写失败的测试**

```ts
{
  const dlg = read('src/components/workbench/BankOpDialog.vue')
  has(dlg, 'testNoteStale(', '变量表接了 testNoteStale（判据只有一处）')
  has(dlg, '路径或正则已改，请重新测试', '过期时给出中文提示')
}
```

- [ ] **步骤 2：运行测试验证失败**

运行：`cd frontend && npm test 2>&1 | grep -c FAIL`
预期：FAIL。

- [ ] **步骤 3：接线**

3a. 导入加 `testNoteStale`。

3b. 加一个计算属性：

```ts
/** 这一行的测试结论是否已过期（改了路径或正则就会）。 */
function isStaleTest(uid: number): boolean {
  const s = testState.value[uid]
  if (!s?.shown) return false
  const r = opForm.value.captureRules.find((x) => x.uid === uid)
  if (!r) return false
  return testNoteStale(
    { path: s.path, regex: s.regex },
    { path: (r.path || '').trim(), regex: (r.regex || '').trim() },
  )
}
```

3c. 模板 note 条上，`v-if="testState[r.uid]?.shown"` 之后加过期分支：

```html
<el-alert
  v-if="isStaleTest(r.uid)" type="warning" :closable="false"
  title="路径或正则已改，请重新测试" class="cc-err-alert"
/>
<template v-else>
  ...原有 note 条内容逐字搬进来...
</template>
```

- [ ] **步骤 4：运行测试与类型检查**

运行：`cd frontend && npm test 2>&1 | tail -20 && ./node_modules/.bin/vue-tsc --noEmit`
预期：PASS，零类型错误。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/workbench/BankOpDialog.vue frontend/scripts/capture-targets.test.mts
git commit -m "feat(BankOpDialog): 测试结论过期时转灰提示，不再替新正则背书"
```

---

## 任务 7：后端 `test_jsonpath` 的零命中诊断

**文件：**
- 修改：`backend/app/services/step_runner.py`（`test_jsonpath`）
- 测试：`backend/tests/test_bank_capture_regex.py`

- [ ] **步骤 1：先找到 `test_jsonpath` 的定义并确认返回体**

运行：`cd backend && rg -n "def test_jsonpath" -A 40 app/`
预期：看到它组装的响应字典与 `values` 字段位置。

- [ ] **步骤 2：编写失败的测试**

在 `test_bank_capture_regex.py` 末尾追加：

```python
async def test_jsonpath_zero_hit_hints_missing_literal(session):
    """零命中时点名模式里数据中不存在的字面量（D5）。"""
    r = await client.post(f"/api/v1/bank/ops/{_op(session).id}/test-jsonpath", json={
        "result": {"rows": [{"username": "viewer1"}]},
        "path": "$.rows[0].username",
        "regex": r"v([A-Za-z0-9]+¡)",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["values"] == []
    assert "¡" in body["hint"]


async def test_jsonpath_zero_hit_no_hint_when_literals_present(session):
    """字面量都在 → 不给诊断（一条多余的 hint 都不给）。"""
    r = await client.post(f"/api/v1/bank/ops/{_op(session).id}/test-jsonpath", json={
        "result": {"rows": [{"username": "viewer1"}]},
        "path": "$.rows[0].username",
        "regex": r"^v([a-z]+[0-9])$",
    })
    assert r.status_code == 200
    assert r.json()["values"] == ["viewer1"]
    assert "hint" not in r.json() or r.json()["hint"] == ""


async def test_capture_values_zero_hit_stays_none(session):
    """运行期零命中仍然是 None —— 诊断不许改存量语义（D5 的核心约束）。"""
    op = _op(session)
    op.capture_rules = [{"var": "u", "path": "$.rows[0].username",
                         "regex": r"v([A-Za-z0-9]+¡)"}]
    out = capture_values({"rows": [{"username": "viewer1"}]}, op.capture_rules)
    assert out == {"u": None}
```

- [ ] **步骤 3：运行测试验证失败**

运行：
```
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_bank_capture_regex.py -q -k "zero_hit"
```
预期：FAIL —— `hint` 字段还不存在。

- [ ] **步骤 4：实现**

在 `step_runner.py` 加纯函数（放在 `apply_capture_regex` 之前）：

```python
# 正则元字符（Python re 语法，与前端 captureTargets.REGEX_META 同集）
_REGEX_META = frozenset(". *+?^${}()[]|\\/".replace(" ", ""))


def longest_literal(pattern: str) -> str | None:
    """模式里最长的那段**字面量**（极大连续非元字符序列）；没有则 None。

    反斜杠转义序列算**一个**内容字符（``\\.`` 是字面点，不是元字符）。
    """
    lits: list[str] = []
    cur: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            cur.append(pattern[i + 1])
            i += 2
            continue
        if ch in _REGEX_META:
            if cur:
                lits.append("".join(cur))
                cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        lits.append("".join(cur))
    return max(lits, key=len) if lits else None


def missing_literal_hint(pattern: str, values: list[Any]) -> str:
    """零命中诊断：点名模式里在数据中不存在的最长字面量。

    只在 ``values`` 为空时调用。**允许误报** —— 所以它只是追加在原有
    「零命中」结论后面的一段话，不改 ``ok``、不关任何闸门之外的判据。
    """
    lit = longest_literal(str(pattern))
    if not lit:
        return ""
    for v in values:
        if isinstance(v, str) and lit in v:
            return ""
    shown = lit if len(lit) <= 20 else lit[:20] + "…"
    return f"模式里的「{shown}」在数据里不存在"
```

在 `test_jsonpath` 组装响应处，零命中时追加：

```python
    if not values:
        hint = missing_literal_hint(str(regex or ""), raw_values)
    else:
        hint = ""
```

并把它放进响应字典（`hint` 为空串时也带上，前端按「空 = 无诊断」处理）。

- [ ] **步骤 5：运行测试验证通过**

运行：
```
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_bank_capture_regex.py -q
```
预期：全过，**存量文案断言一条没动也全过**。

- [ ] **步骤 6：Commit**

```bash
git add backend/app/services/step_runner.py backend/tests/test_bank_capture_regex.py
git commit -m "feat(bank): 零命中诊断点名缺失字面量，运行期语义不变"
```

---

## 任务 8：文档同步

**文件：**
- 修改：`docs/superpowers/specs/2026-09-29-op-edit-dialog-design.md`（§4.2.2 加一行指向）
- 修改：`docs/user-manual.md`（7.9 / 7.10 节）
- 修改：`docs/superpowers/specs/2026-09-30-capture-regex-anchor-design.md`（状态标记）

- [ ] **步骤 1：旧规格加指向**

在 `2026-09-29-op-edit-dialog-design.md` 的 `#### 4.2.2` 标题下、正文前插入：

```markdown
> ⚠️ 本节的推导规则已由 `2026-09-30-capture-regex-anchor-design.md` §3.2 **取代**：
> 加了首尾锚（`^…$`）、捕获组吞并同类字符、以及「容错 / 精确」两种模式。
> 原规则 `escape(prefix) + '(' + charClass(S) + ')'` 的 prefix 在捕获组外，
> 永远不会进值 —— 这正是新规格 §2 的 D1。
```

- [ ] **步骤 2：用户手册补三段**

在 `docs/user-manual.md` 的 7.10 节「值太长时会给告警」那条之后插入：

```markdown
- **拖选推导出来的正则有两种模式，note 条上可以切**：
  - **容错**（默认）：给你**整个连续的同类字符段**，用字符类匹配
    （`[A-Za-z0-9]+` 这种）。适合 token 每次都变的内容（JWT、时间戳）——
    内容变了也照样命中。副作用是：连写无分隔符的数据
    （比如 `AV123IBV123I`）会给你**整段**，因为「整个同类段」就是整串。
  - **精确**：组内**逐字锁死**你框的那段。适合值固定的内容（用户名、固定 ID），
    也**是解决连写数据的唯一出路**：`AV123IBV123I` 里框 `AV123`，
    切精确就得到 `^(AV123)IBV123I$`，只命中 `AV123` 一处。
- **框选没框全也没关系**：同类的连续字符会一起被包进结果。在 `viewer1` 里框
  `iewer1`，容错模式给出的是 `viewer1`（开头的 `v` 会被一起包进去），不是 `iewer1`。
- **推出的正则会被当场验一遍，抠不出你框的那段就宁可不推**（note 条会说明原因）。
  这是为了防「正则过度捕获」——比如在 `user-abc123` 里框 `abc123`，
  旧规则会给你 `user`，新规则给 `abc123`。
- **改了路径或正则之后，那条测试结论就作废了**：note 条会转黄提示
  「路径或正则已改，请重新测试」。上一轮的绿色「命中 1 个」只代表**上一轮**
  测的那条正则，不会替你现在这条从没测过的背书。
- **模式里有数据中不存在的字面量会静默零命中**（比如正则里手滑多打一个 `¡`）：
  变量会一直是 `null` 且**不报错**。点「测试」会在结论里点名那个字面量
  （「模式里的「¡」在数据里不存在」）。运行期不报错是刻意的 ——
  「这一轮没取到值」和「规则写错了」是两件事，不该在取数时混为一谈。
```

- [ ] **步骤 3：新规格标状态**

在 `2026-09-30-capture-regex-anchor-design.md` 顶部「日期」后加一行：

```markdown
状态：**已实施**（计划：`docs/superpowers/plans/2026-09-30-capture-regex-anchor.md`）
```

- [ ] **步骤 4：Commit**

```bash
git add docs/superpowers/specs/2026-09-29-op-edit-dialog-design.md \
        docs/superpowers/specs/2026-09-30-capture-regex-anchor-design.md \
        docs/user-manual.md
git commit -m "docs: 同步推导规则变更、容错/精确两模式与四条已知限制"
```

---

## 任务 9：DoD 三关验证

**文件：** 无新增，只跑命令

- [ ] **步骤 1：质疑者审计**

对 `git diff m1-foundation...HEAD` 逐项核查，每项**写下结论**（发现问题就修 + 补回归测试）：

| 审计项 | 判据 |
|---|---|
| 协议/语义正确性 | 存量 `capture_rules` 逐字不变；`search` vs `finditer` 的分工没被动 |
| 安全 | 新加的正则片段是否可能绕过 `ensure_safe_regex`；`literalInPattern` 是否会把 ReDoS 模式喂给 `re` |
| 存量兼容 | `capture_values` 零命中仍 `None`；存量 400 文案逐字未变 |
| 前后端契约 | `hint` 字段前端怎么读、空串与缺省是否等价 |
| 错误文案 | vendor-neutral、无整页倾倒、无 500 逃逸（`RecursionError` 那条已有分支不许被绕过） |

- [ ] **步骤 2：实际验证**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_bank_capture_regex.py tests/test_bank_preview_ep.py tests/test_json_canonical.py -q
cd frontend && npm test 2>&1 | tail -5
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```

预期：全部通过。`vue-tsc` 必须零错误。

- [ ] **步骤 3：测试工程师测试（≥5 个边界用例）**

临时脚本放 `/tmp`，不污染工作区：

1. 空选段 / 起点越界 / 错一格 → 仍返回 `null`，不抛
2. 值含代理对 emoji → 吞并不得切碎代理对
3. `¡` 类非 ASCII 字面量 → `literalInPattern` / `longest_literal` 都能抽出来
4. 只填正则模式的 `MAX_VALUE_LEN` 存量豁免不变
5. 模式含 `\w` 的跨语言差异 → 记为已知限制，确认测试通道的提示文案在场
6. 连写数据 + 精确模式 → 只命中一处

- [ ] **步骤 4：报告**

输出含命令、退出码、PASS/FAIL 证据的测试报告，缺陷按阻塞/严重/一般分级。

---

## 自检

**规格覆盖度：** 规格 §4 的 13 条契约变更 —— 1/2/3 → 任务 1-3；4（`charClassFor` 不动）→ 任务 2 步骤 3 的注释显式声明；5/6 → 任务 4；7 → 任务 5；8 → 任务 6；9 → 任务 7；10（`capture_values` 不动）→ 任务 7 步骤 2 的 `test_capture_values_zero_hit_stays_none` 钉死；11 → 任务 2 步骤 1；12 → 任务 4 步骤 1；13 → 任务 7 步骤 2。规格 §8 用户手册 → 任务 8。规格 §5.3 的六个边界用例 → 任务 9 步骤 3。全部有归属。

**占位符扫描：** 任务 7 步骤 1 是「先找到定义并确认返回体」—— 这是唯一一个必须先读代码的步骤（我还没读过 `test_jsonpath` 的实现），它有明确的产出（行号与返回体形状），不是占位符。

**类型一致性：** `DeriveMode`、`DerivedRegex`、`VerifyOutcome`、`CurrentRuleTarget`、`TestedTarget` 五个类型都在首次使用的任务里定义，后续任务只引用不重定义。`deriveSubstringRegex` 的第四参在任务 2 定义、任务 5 调用，一致。
