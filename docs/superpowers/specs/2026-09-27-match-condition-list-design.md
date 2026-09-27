# 匹配条件改框线列表规格（2026-09-27）

## 1. 目标与范围

把「路由匹配条件」四组（Header/Query/Path/Body）的行，从当前的无框 flex 行改成与「响应头」一致的**带框线表格**形态：每格 `1px solid #ebeef5`、表头 `#fafafa`、表格下方「+ 新增」。

参照实现是 `KvEditor.vue`（响应头/请求头共用）的 `.kv-table`。

**只改前端呈现与组件划分**，不动：
- 后端任何逻辑（匹配语义、`match_mode`、字段路径解析全部不变）
- 数据结构（`match_conditions` 的 `key/operator/value/caseInsensitive` 四个字段不变）
- 匹配条件的手册文案（匹配语义完全未变。§6 删掉的是前端虚报的三个占位符，不影响用户可见语义，故手册无需同步）

**不在范围内**（发现问题记入 §7，不在本次修）：抽屉里 AI 生成匹配条件、试一试抽屉的命中测试。

## 2. 表格形态（已定稿）

四列，末列合并 Aa/测 与删除：

```
┌──────────────┬──────────┬─────────────────────┬──────────────┐
│ key          │ 运算符   │ value               │              │  ← 第四列表头留空
├──────────────┼──────────┼─────────────────────┼──────────────┤
│ Content-Type │ 等于 ▾   │ application/json    │ Aa        🗑 │  ← space-between
│ X-Request-Id │ 正则 ▾   │ 输入正则表达式…      │ 测        🗑 │
│ Authorization│ 存在 ▾   │                     │           🗑 │  ← 存在/不存在时值格留空
└──────────────┴──────────┴─────────────────────┴──────────────┘
[+ 新增]
```

- 列宽：`key` 30%、`运算符` 92px 固定、`value` 取剩余、操作列 66px 固定。用 `<colgroup>` + `table-layout: fixed` 声明，列宽不随内容跳。
  - **⚠️ 2026-09-27 已改：操作列 66px → 96px**（父级 `ExampleEditor.vue` 的四个 colgroup 一起改）。根因是「正则」行要同列放下 Aa+测+🗑 **三个**控件，66px 下只剩 5px 可挤（62px 内容盒 − 最小需求 57px）。按 66px 重新推导会得出"别再往这一列加东西"的错误结论。权威宽度预算与**失效测法**（别用 `clientWidth − scrollWidth` 当余量，真判据是逐控件宽度之和）在 `frontend/src/components/workbench/MatchCondRow.vue` 的 `.mcr-acts` 上方注释；`frontend/src/utils/matchOps.ts` 文件头也提到这一列，两处都别自己维护数字。
- 操作列内容 `display:flex; justify-content: space-between`：辅助控件（Aa 方块 / 「测」文字）在左，🗑 在右。Aa 与 🗑 之间至少 4px。
- 表头第四格留空 `<th></th>`——响应头的操作列也是空 `<th>`，沿用先例。
- 表头文案 `key │ 运算符 │ value`，与响应头 `key / value` 同为英文小写。
- 辅助控件的出现条件沿用现状：Aa 仅 `equalTo/notEqual/contains/notContains`；「测」仅 `matches`；`absent/exists` 时值格与辅助位都空。
  - **⚠️ 已于 2026-09-27 修正（见 `frontend/src/utils/matchOps.ts` 的 `showsCaseToggle`）**：上面「Aa 仅 4 个字面算子」是**错的**，本条「沿用现状」沿用的正是一个 bug。后端 `mock_router._check_condition` 的 `if case_insensitive: lower()` 位于**所有算子分支之前**，ci 对除 `absent/exists` 外的每个算子都生效（含 `matches` 与未知算子兜底）；用户手册算子表与示例 1 的注也早已承诺「可开启忽略大小写」「含正则」。正确口径是**「除 `absent/exists` 外全部」，与 `showsValueInput` 同一份排除集**。若照本条重新推导实现，会把该 bug 原样写回去。
- **组内标题「Header 条件 / Query 条件 / …」删掉**：分段控件已经写了分组，重复。

### 已知的形态不齐（用户已确认接受）

同一格里「测」是文字链接按钮、「Aa」是 24px 方块按钮，两者形态不同。保持现状不强行统一——统一要把「测」也改成方块图标按钮，属于另一轮改动。

## 3. 组件划分：抽 `MatchCondRow.vue`

`ExampleEditor.vue` 已 2383 行，其中四组的行模板**高度重复共 111 行**（headers 24 / query 24 / path 25 / body 38）。本次要改的正是这四份，且今后这排控件的任何调整都要改四遍。因此把**单行**抽成组件，四组共用。

四组的差异只有 **key 控件**：

| 组 | key 控件 | 联想源 | placeholder | 其它 |
|---|---|---|---|---|
| headers | `el-autocomplete` | `headerNameSuggestions` | `Header 名（联想）` | `clearable` + `@select` |
| query | `el-input` | — | `Query 参数名` | — |
| path | `el-autocomplete` | `pathParamSuggestions` | `路径参数名` | `clearable` + `@select` |
| body | `el-input` | — | `字段路径：JSON 点号 / 表单 key / XML 标签 / $raw 整文` | 另加 `title` 长说明 |

运算符下拉、`VarInput`、Aa、「测」、🗑 五部分四组**完全一致**。

### 3.1 组件边界

`MatchCondRow.vue` 只做一件事：**渲染一条匹配条件行**。它**不认识** Header/Query/Path/Body 的区别——分组差异全部由 props 传入。

props：

| prop | 类型 | 说明 |
|---|---|---|
| `item` | `MatchCondition` | 条件对象。组件内直接改它的字段（沿用现状：父级也是直接改 `item.key` 等，不走 emit） |
| `readonly` | `boolean` | 只读态：输入禁用、🗑 不渲染 |
| `operatorOptions` | `{label,value}[]` | 运算符选项集，由父级决定。子组件在渲染前会检查 `item.operator` 是否命中，不命中则补一个原值选项（见 §6） |
| `keyMode` | `'autocomplete' \| 'input'` | key 用联想框还是普通输入框 |
| `keyPlaceholder` | `string` | |
| `keyTitle` | `string?` | body 组的 `title` 长说明，其余不传 |
| `suggestions` | `FetchSuggestions`? | 仅 `keyMode==='autocomplete'` 时传 |
| `bankVars` / `bankVarSources` / `requestCtx` | 透传给 `VarInput` | 数据银行变量联想所需 |

emits：`remove`（父级处理删除，因为要传 `group` 与 `idx`）

`item` 由子组件直接改字段（不逐字段 emit）。前端**没有 eslint 配置**（已查 `.eslintrc*` / `eslint.config.*` 均不存在），`vue/no-mutating-props` 不会报；父级当前也是直接改 `item.key` 等，行为一致。

同时移入子组件的既有逻辑（这四个函数目前只被这四份模板调用，移出后父级不再有残留引用）：
- `getMatchValuePlaceholder(op)` —— 值输入框 placeholder
- `testMatchRegex(item)` —— 「测」按钮的 `ElMessageBox.prompt` 流程，仅依赖 `item`
- 运算符「无值」判定：`['absent','exists'].includes(item.operator)`
- Aa 可见性判定：`['equalTo','notEqual','contains','notContains'].includes(item.operator)`

留在父级的（依赖父级状态或跨组共用）：`headerNameSuggestions`、`pathParamSuggestions`（依赖 `apiPathParams`）、`addMatchCondition`、`removeMatchCondition`、各组空态文案与 `v-if` 守卫（`hasPathParams` / `canHaveBody`）、两条 `ee-body-hidden-warn` 警示条。

### 3.2 样式归属

样式按**元素归属**拆，不按「表格 vs 行」拆：

- **子组件**（`MatchCondRow.vue`，`.mcr-*` 前缀）：`<tr>` 与四个 `<td>` 的样式——竖直对齐、控件占满格宽、等宽字体、Aa/测 与删除的两端对齐。
- **父级**（`ExampleEditor.vue`，`.ee-match-tbl`）：`<table>` / `<colgroup>` / `<thead>` / `<th>` 的框线与表头底色。**这一条是被迫的**：`<table>` 与 `<th>` 渲染在父级模板里（子组件只产出一个 `<tr>`），而 Vue 的 scoped CSS 只作用于本组件自己的模板元素，子组件的 scoped 规则够不到父级的 `<th>`。硬塞进子组件就得让每行各自包一张表，DOM 变成四张嵌套表。
- **父级**：组容器（`.ee-match-group` 的背景/边框/圆角），四组共用。

删除随之失效的样式：`.ee-match-items`、`.ee-match-item` 及其 `:deep()` 子规则、`.ee-match-group-title`、`.ee-match-op` / `.ee-match-key` / `.ee-match-val` 的旧 flex 宽度。`.ee-match-group`、`.ee-match-empty`、`.ee-match-add`、`.ci-toggle` 保留（后两个若改名需同步模板）。

## 4. 空态与只读态

- **空态**：该组无数据时，表格整体不渲染，只显示一行 `.ee-match-empty` 文案 + 「+ 新增」按钮。四组文案沿用现状（「暂无 Header 条件，不限制请求头」等）。Path/Body 另有「当前接口无路径参数」/「当前接口一般不带请求体」的外层 `v-else` 分支，不动。
- **只读态**：`readonly` 时 key/运算符/值输入全部 `disabled`；🗑 与「+ 新增」不渲染；「测」按钮仍可用（纯浏览器端校验，无副作用）。`ci-toggle` 仍渲染但 `disabled`。

## 5. 行为不变项（回归重点）

以下四条是本次**最容易在抽组件时搞坏**的路径，实现后必须逐组验证：

1. key 联想：headers 走 `COMMON_HEADERS`，path 走 `apiPathParams`（来自接口 path 的 `{param}`）；`@select` 要把 `v.value` 写回 `item.key`。
2. 值格的数据银行变量联想：`VarInput` 的 `bankVars` / `bankVarSources` / `requestCtx` 三个 prop 必须透传不断。父级传的是 `captureVarNames`（前置步骤会捕获的变量名）。
3. `testMatchRegex` 的正则标志取 `item.caseInsensitive ? 'i' : ''`——依赖 Aa 的同一个字段，抽组件后别写死。
4. `readonly` 下 🗑 消失但行仍在；`absent/exists` 时值格空但 Aa/「测」也不出现。

## 6. 顺带修的既存缺口：前端虚报的三个运算符

`getMatchValuePlaceholder` 里除了 7 个真实运算符，还认 `equalToJson`、`matchesJsonPath`、`equalToXml`。查证结果：**后端 `_check_condition` 只实现 7 个算子**（`absent`/`exists` 走存在性判断，`equalTo`/`notEqual`/`contains`/`notContains`/`matches` 走字面比较），任何未知算子落到函数末尾的 `return actual_str == expected_str`，即**静默按 `equalTo` 处理**。

也就是说这三个值是前端单方面虚报的：UI 从未提供过，后端也从未支持。写进 placeholder 只会让人以为存在「JSON 深度相等」这种能力。

处理：

1. **删掉** `getMatchValuePlaceholder` 里 `equalToJson` / `matchesJsonPath` / `equalToXml` 三条。它们删除后无引用（值格 placeholder 回落成按算子给默认文案）。
2. **下拉对未知值自愈**：若 `item.operator` 不在 `operatorOptions` 里（只可能来自手改/导入的脏数据），子组件把当前值补成一个额外选项，label 直接显示原值（如 `equalToJson（未知）`），而不是留空白。空白下拉会让用户看不出这条条件到底在算什么，补成可见选项至少不隐藏现状。

不做的事：**不**把这三个值补成可选入口。补了就等于允许用户创建后端会当 `equalTo` 静默算错的条件，比现状更危险。

## 7. 记录但本次不修

- `.ee-match-op-help` 是改动前就存在的死样式（模板里已无对应元素），与本次无关，未删。
- 面板更窄时值格会先变窄（key 30% + 运算符 92px + 操作列 66px 都是固定/百分比）。若实测在常用宽度下值格低于 ~120px，改用 `key` 24% 或给值格加 `min-width`。
