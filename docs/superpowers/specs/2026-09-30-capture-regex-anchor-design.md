# 捕获正则的边界与消歧 —— 设计规格

日期：2026-09-30
状态：**已实施**（计划：`docs/superpowers/plans/2026-09-30-capture-regex-anchor.md`）
取代：`2026-09-29-op-edit-dialog-design.md` §4.2.2（推导规则）、`2026-09-30-capture-flexible-design.md` §5.3/§5.4（只填正模式的闸）

---

## 1. 目标与非目标

### 目标

修掉「拖选推导出来的正则不准」的四个缺陷，并给用户一个显式的取舍开关：

| 编号 | 缺陷 | 现象 |
|---|---|---|
| **D1** | 捕获组不含紧邻的同类字符 | `viewer1` 里框 `iewer1` → 捕获 `iewer1`，开头的 `v` 丢了 |
| **D2** | 没有收尾锚，一个值里多处匹配 | `AV123IBV123I` 用 `v([A-Za-z0-9]+)` 命中 2 处 |
| **D3** | 字符类无上界 → 过度捕获，且闸门放行 | `viewer1token` 框 `viewer1` → 捕获 `viewer1token`；`user-abc123` 框 `abc123` → 捕获 `user` |
| **D4** | 测试结论陈旧 | 改完正则不重测，上一次的绿色「命中 1 个」继续替新正则背书 |
| **D5** | 零命中静默 | 模式里有数据中不存在的字面量 → 变量恒为 `null`，无任何提示 |

### 非目标（YAGNI）

- **不做 JSONPath 过滤表达式**。实测项目用的 `jsonpath_ng.parse`（`step_runner.py:36`）**不支持** `[?(@.x=="y")]`：

  ```
  '$.rows[?(@.k=="av")].t' -> FAIL JsonPathLexerError: Unexpected character: ?
  ```
  （`jsonpath_ng.ext.parse` 支持，但项目没引。要「只取 av」今天只能写死下标 `$.rows[0].k`。）

- **不解决「连写无分隔符」数据的中段抠取**。`AV123IBV123I` 里框 `AV123` 想要 `AV123` —— 见 §6 已知限制。
- **不动 `synthRegexFromSelection`**（只填正模式的 `"键": 值` 形态）。它已经是锚在键上的，键在 `T` 里唯一，本来就没有 D1/D2/D3。
- **不动存量 `capture_rules`**。本规格只改「新拖选时推导出什么」，已落库的规则一个字不改。

---

## 2. 缺陷本体与证据

全部为 2026-09-30 实测（Python `re` 与项目 `pickRule.ts` 同一套语义）。

### D1 / D3：推导规则的形状本身

现状实现（`pickRule.ts:288-305`，规格 §4.2.2 原文）：

```
prefix = V[0 : selStart]
regex  = escape(prefix) + '(' + charClass(S) + ')'
```

- **prefix 在捕获组外** ⇒ 它是锚点，**永远不会进值**。D1。
- **`charClass(S)` 无上界** ⇒ 捕获 ≥ 选段，且可能远远超出。D3。

### D3 为什么能静默落库

「应用」闸 `applyGateOpen`（`captureTargets.ts:187`）判据只有 `tested && ok`，
**从不比对「捕获值 == 用户框选的那段」**。于是一条过度捕获的「猜的」正则
照样绿灯放行、照样写进 `capture_rules`。

### D2：为什么「命中多条」在 `path + regex` 模式下不成立

后端 `apply_capture_regex`（`step_runner.py:1105`）用 `rx.search` —— 一个值里**只出第一个**。
多命中只来自两个来源：

1. JSONPath 命中了多个**值**（每值各出一个）
2. 「只填正则」模式的 `finditer`（`step_runner.py:1164`）取**全部**

所以 D2 在 `path + regex` 模式下的真实形态是「正则自己能在一个值里反复命中，
而用户要的是其中一处」—— `^…$` 收尾锚是唯一可靠的解法。

### D4：绿标为什么是假的

`BankOpDialog.vue:449` 渲染的是 `testState[uid].regex` —— **上次测试时的快照**。
`testState` 只在 `clearRun()`（换试运行样例）时清空；`v-model="r.regex"`（`:392`）
改输入框**不会**让它失效。实测截图：输入框 `v([A-Za-z0-9]+¡)`，绿标下写着
`命中 1 个 … + v([A-Za-z0-9]+)` —— 两边不是同一条正则。

### D5：`¡` 为什么会静默死

```
re.search('v([A-Za-z0-9]+¡)', 'viewer1')  ->  None
```

`¡` 是字面量，数据里没有。`apply_capture_regex` 匹配不上就 `continue`
→ `values == []` → `capture_values` 走 `bank[var] = None`（`step_runner.py:1238-1239`），
**不报错**。这正是 `pickRule.ts:144-148` 自己警告过的「绿灯 + 规则静默死」。

---

## 3. 设计

### 3.1 两种推导模式（唯一的用户可见取舍）

| 模式 | 语义 | 组内 | 边界取自 |
|---|---|---|---|
| **容错**（默认） | 「给我整个 token，它的内容下次会变」 | `charClass(run)` | **run** = 选段向两侧吞并紧邻同类字符后的整段 |
| **精确** | 「就是这几个字，一个不差」 | `escapeLiteral(S)` | **S** = 用户框选的那段，原样 |

两者**只在「组内填什么 + 边界取哪段」上不同**，锚的处理完全一致。

> 为什么默认容错：与存量推导的**语义**一致（按形状匹配），存量用户拖选时
> 心智模型不变；D1 的修复（run 吞并）也正好落在容错这一侧。
> 精确是新增的、给「值固定」的场景用的。

### 3.2 推导算法

```
V        = 原值（解码后的字符串）
S        = 用户框选的那段（V 的真子串）
selStart = S 在 V 中的起点
```

**第一步：算 run（仅容错模式）**

`run` 的字符集由 `charClassFor(S)` 命中哪个分支决定：

| `S` 的构成 | 同类字符谓词 | 吞并 |
|---|---|---|
| 全是 `[A-Za-z0-9]` | `/[A-Za-z0-9]/` | 向两侧吞到非同类为止 |
| 匹配 `[\w\-=.]`（JS `\w` 是 ASCII） | `/[A-Za-z0-9_\-.=]/` | 同上 |
| 兜底（S 不是任何形状） | —— | **不吞并**（S 已是字面量转义，没有「类」的概念） |

**第二步：算锚**

组外紧邻的那段（容错取 run 之外，精确取 S 之外）经 `escapeLiteral` 后，
**连续空白折叠成 `\s+`**（沿用现有 `(?:\\ |\s)+` → `\s+` 的折法，它认得 `\ ` 是**一个**空白单元）。

**第三步：拼装**

```
regex = '^' + 前锚 + '(' + 组内 + ')' + 后锚 + '$'
```

`^` / `$` **总是补**，哪怕锚为空（`^([A-Za-z0-9]+)$`）。
它们的作用不是「更精确」，而是**保证一个值里只可能命中一处** —— 这是 D2 的解法。

**第四步：自检（不可绕过）**

推导完立刻在 JS 里 `new RegExp(regex).exec(V)`：

- 编译失败 → 拒绝推导
- 零命中 → 拒绝推导
- 捕获值 **≠ 期望值**（容错期望 `run`，精确期望 `S`）→ 拒绝推导，**并把实际捕获值摆出来**

拒绝时给的是一句中文原因，**不产出「猜的」正则** —— 沿用既有原则
「宁可不给，也不给一条静默不匹配的规则」。

这一步同时兜住 D3：`viewer1token` 框 `viewer1` 时，run 就是整串，期望值与捕获值
天然相等，不会被误拒；而真正的不一致（字符类与 run 不匹配、吞并被后续字符打断）
一律拦下。

### 3.3 已验证样例（2026-09-30 用真实算法原型跑过，10/10 通过）

| 用例 | V | 框选 | 模式 | 推出 | 捕获 |
|---|---|---|---|---|---|
| D1 | `viewer1` | `iewer1` | 容错 | `^([A-Za-z0-9]+)$` | `viewer1` ✅ **D1 修好** |
| D1 | `viewer1` | `iewer1` | 精确 | `^v(iewer1)$` | `iewer1` |
| JWT | `Bearer eyJhbGciOi.J9.abc` | 整段 | 容错 | `^Bearer\s+([\w\-\.=]+)$` | `eyJhbGciOi.J9.abc` ✅ **用户指定的目标形状** |
| 连写 | `AV123IBV123I` | `AV123` | 精确 | `^(AV123)IBV123I$` | `AV123` ✅ 只命中一处 |
| 连写 | `AV123IBV123I` | `AV123` | 容错 | `^([A-Za-z0-9]+)$` | `AV123IBV123I`（§6 限制 1） |
| 分隔 | `xx abc yy` | `abc` | 容错 | `^xx\s+([A-Za-z0-9]+)\s+yy$` | `abc` ✅ |
| 下划线 | `v_iewer1` | `iewer1` | 容错 | `^v_([A-Za-z0-9]+)$` | `iewer1` ✅ **不回归存量** |
| D3 原例 1 | `viewer1token` | `viewer1` | 容错 | `^([A-Za-z0-9]+)$` | `viewer1token`（run 即整段） |
| D3 原例 2 | `user-abc123` | `abc123` | 容错 | `^user-([A-Za-z0-9]+)$` | `abc123` ✅ **D3 修好**（原为 `user`） |
| D3 原例 3 | `a.b(c)*` | `b` | 容错 | `^a\.([A-Za-z0-9]+)\(c\)\*$` | `b` ✅ |

> **JWT 那一行的形态说明**：用户提的目标形状是 `^Bearer\s+([A-Za-z0-9._-]+)$`，
> 实际产出是 `^Bearer\s+([\w\-\.=]+)$`。两者对 ASCII **完全等价** —— 差别只在
> `charClassFor` 的第二个分支产出 `\w`（存量契约，逐字不动，见 §4.4）。
> **不要为了「看起来一样」去改 `charClassFor`**：那会让它的 11 条测试全红，
> 且 `\w` 在 JS 与 Python 里语义不同（§6 限制 2），改它等于把这处差异挪到别处。

### 3.4 模式切换的闸

note 条上给「容错 / 精确」两个切换。**切换后 `gate` 必须复位为 `{tested:false, ok:false}`** ——
换出来的正则是一条**没测过**的新正则，允许拿旧的绿灯放行就是 D4 的复刻。

### 3.5 D4：测试结论陈旧

`testState[uid]` 已经存了 `path` 与 `regex`（`BankOpDialog.vue:1503`），只是**从没人比对**。

判据（纯函数，进 `captureTargets.ts`）：

```
stale = state.shown && (state.path !== 当前 path || state.regex !== 当前 regex)
```

`stale` 时：note 条转灰 + 「路径或正则已改，请重新测试」。

**不清空**旧结论（用户要看到「上次测出 1 个」这个事实），只是不许它继续代表当前正则。

### 3.6 D5：零命中的诊断（只在测试通道）

**运行期语义一个字不动**（`path+regex` 零命中仍是 `None`）—— 那是存量契约，
改成报错是破坏性变更。诊断只加在 `test_jsonpath` 这条**测试**通道上，
因为那正是用户发现自己正则写错的地方。

做法：模式里抽**最长的一段字面量**（极大连续非元字符序列），若它**不在**目标文本里，
就在结论里点名它。

| 模式 | 目标文本 | 抽出的最长字面量 | 结论 |
|---|---|---|---|
| `v([A-Za-z0-9]+¡)` | `viewer1` | `¡` | 「零命中：模式里的 `¡` 在数据里不存在」 |
| `^tok(en)$` | `token` | `tok`（`en` 是括号内的） | 正常命中，不报 |

**误报边界（必须写进测试）**：字面量抽取是**启发式**，允许误报。因此诊断只作为
**灰色提示文案**追加在原有「零命中」结论后面，**不改 `ok`、不关闸门之外的任何东西**。
抽不出可疑字面量时退回原有文案，一个字都不改。

---

## 4. 契约变更清单

| # | 位置 | 变更 |
|---|---|---|
| 1 | `pickRule.ts` `deriveSubstringRegex` | 签名加 `mode: 'shape' \| 'literal'`（默认 `'shape'`）；实现换成 §3.2 四步。**返回体扩成 `{prefix, suffix, regex, expected, mode}`**：`prefix`/`suffix` 是**锚的原文**（供 note 条核对，不是转义后的串，4 条测试钉着它），`expected` 是自检的期望捕获值 |
| 2 | `pickRule.ts` 新增 `sameClassRun()` | 纯函数，算 run 的起止 `[a, b)`；三个分支按 `charClassFor` 的判据对齐。**必须是连续段** —— 吞并跨过一个非同类字符得到的跨度会让字符类匹配不上（自检会拒，但那是对用户可见的误拒，宁可算法就不产生） |
| 3 | `pickRule.ts` 新增 `verifyDerived()` | 纯函数，跑 §3.2 第四步自检，返回 `{ok}` 或 `{ok:false, reason, actual}` |
| 4 | `pickRule.ts` `charClassFor` | **逐字不动**。它是 run 判据的**唯一真源**，改它就是改契约 |
| 5 | `captureTargets.ts` 新增 `testNoteStale()` | 纯函数，§3.5 判据 |
| 6 | `captureTargets.ts` 新增 `literalInPattern()` | 纯函数，§3.6 字面量抽取 |
| 7 | `PickableBodyBox.vue` | note 条加「容错/精确」切换；切换复位 gate；推导失败时展示 `verifyDerived` 的原因 |
| 8 | `BankOpDialog.vue` | note 条接 `testNoteStale`，转灰 + 提示 |
| 9 | `step_runner.py` `test_jsonpath` | 响应加 `hint` 字段（可选），承载 §3.6 诊断 |
| 10 | `capture_values` | **不动**（D5 只加诊断，不改运行期语义） |
| 11 | `pick-rule.test.mts` | 24 条 `deriveSubstringRegex` 断言按新形态重写（逐条核对，不许删） |
| 12 | `capture-targets.test.mts` | 新增 `testNoteStale` / `literalInPattern` 断言 |
| 13 | `test_bank_capture_regex.py` | 新增 `hint` 字段断言 + 存量文案逐字不变断言 |

---

## 5. 测试策略

### 5.1 前端（`npm test`，Node 直接跑 `.mts`）

- `deriveSubstringRegex` 的四种模式 × §3.3 四条样例，逐条钉死**产出串**
- run 吞并的边界：左吞 / 右吞 / 双侧不吞（兜底分支）/ 撞到非同类即停
- `verifyDerived` 的三条拒绝路径：编译失败 / 零命中 / 捕获值不符
- **自检必须能抓住 D3 的原始三例**（`viewer1token`、`user-abc123`、`v_iewer1`）
- 存量形态回归：`charClassFor` 11 条、`escapeLiteral`/`escapeRegex` 逐字不变
- 只填正模式（`synthRegexFromSelection`）**逐字不变**的回归断言

### 5.2 后端（MySQL 测试库，不用 sqlite）

命令：`MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test pytest <文件> -q`

- `test_jsonpath` 返回 `hint` 的三种情形：字面量缺失 / 字面量都在 / 抽不出字面量
- **存量文案逐字不变**：`test_bank_capture_regex.py` 现有的 400 文案断言一条不许动
- 运行期零命中仍是 `None`（D5 的核心：诊断不许改运行期语义）

### 5.3 边界用例（AGENTS.md DoD 第三关要求 ≥5 个）

1. 空选段 / 起点越界 / 坐标系错一格 → 仍返回 `null`（不得抛）
2. 选段含字面换行（`<input>` 会清洗 LF/CR，见 `pickRule.ts:135-148`）→ 转义后不过 DOM 也不丢
3. 值含代理对 emoji（`renderedToSourceOffsets` 的 UTF-16 口径）→ 吞并不得切碎代理对
4. `¡` 类非 ASCII 字面量 → `literalInPattern` 必须能抽出来（不能只认 ASCII）
5. 模式含 `\w` 的跨语言差异 → 只填正则模式在 JS 下可能少命中，**记为已知限制**（§6），不修
6. `path` 为空（只填正则）时 `apply_capture_regex_document` 不受 `MAX_VALUE_LEN` 约束的存量行为不变

---

## 6. 已知限制（如实记录，不假装能解决）

1. **连写无分隔符的数据，容错模式一定给整段。** `AV123IBV123I` 框 `AV123`，
   run 吞并后是整串 ⇒ `^([A-Za-z0-9]+)$` ⇒ 捕获 `AV123IBV123I`。这不是 bug，
   是「按形状给整个 token」的定义本身。出路：切**精确**模式（给 `^(AV123)IBV123I$`），
   或手写非贪婪 + 终止锚（`^([A-Za-z0-9]+?)I`）。用户手册会写明。

2. **`\w` / `\d` 的跨语言差异。** JS 的 `\w` 是 ASCII，Python `re` 的 `\w` 含 Unicode 词字符。
   只填正则模式在**前端本地求值**（`matchDocument`，`captureTargets.ts:143`），
   所以一条含 `\w` 的正则可能在测试时少命中、在后端却能命中。
   `path + regex` 模式不受影响（它走后端 `test_jsonpath` 求值）。
   本次**不修**（修它要么把只填正模式的测试也发到后端、要么在 JS 里重写 Python 的 `\w` 语义，
   两个都是范围外的改动）。测试通道的结论里会带上一句说明。

3. **前缀锚是选段之前的全部文本，没有截断。** 值很长时推出的正则会很长
   （受 `MAX_CAPTURE_PATTERN_LEN` 8000 保护，超了明确报错不静默截断）。
   不加「只取前 N 个字符」的启发式 —— 那会让锚在中间数据变化时静默失配。

---

## 7. 错误文案（面向用户，不出现英文类名与引擎原文）

| 场景 | 文案 |
|---|---|
| 自检：零命中 | 「推出的正则匹配不上这个值，已放弃推导；请重新框选或手写正则」 |
| 自检：捕获值不符 | 「推出的正则抠出来的不是 you 框的那段（实际 `X`），已放弃推导；请重新框选或改用精确模式」 |
| 自检：编译失败 | 「推出的正则语法不对，无法在浏览器里验证，已放弃推导」 |
| D5 诊断 | 「零命中（0 个）；模式里的 `¡` 在数据里不存在」 |
| 精确模式已知限制 | 不弹窗，写在 note 条的「精确」开关 tooltip 里 |

> 文案里出现的是**用户自己的模式片段**，不是引擎原文（`re.error` 的 str 内嵌用户串且截断防倾倒堆栈，
> 沿用 `step_runner.py:1077` 的既有处理）。

---

## 8. 用户手册同步（AGENTS.md DoD 要求）

`docs/user-manual.md` 7.9 / 7.10 节：

- 「正则」字段的说明补上**容错 / 精确**两种推导与切换入口
- 补「框选没框全也没关系：同类的连续字符会一起被包进结果」
- 补 §6 的三条已知限制（连写数据、精确模式出路）
- 补「改了路径或正则之后，那条测试结论就作废了，要重新点测试」

---

## 9. 明确不做

- 不引入 JSONPath 过滤表达式（引擎不支持，改动在 `jsonpath_ng`）
- 不改 `charClassFor`（它是 run 判据的真源）
- 不改只填正模式的 `synthRegexFromSelection`
- 不改运行期零命中语义（`None` 仍然是 `None`）
- 不做「只取第 N 处匹配」的显式控件（`^…$` 已经保证一值一处；真要多值筛选请用 JSONPath 下标）
