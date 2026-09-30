# SQL 格式化改为 Navicat 风格 + 卡片头部收敛 执行计划

> 说明：本文件是**执行计划**（brainstorming 阶段与 writing-plans 阶段已于 2026-09-30 合并完成，
> 三项设计决策均已获用户批准，故不再另写 spec 文件）。

日期：2026-09-30
状态：**已实现**（2026-09-30 实现完毕并回写本文件）

| 提交 | 内容 |
|---|---|
| `8f997e7` | 格式化改为 Navicat 风格子句换行 |
| `e0191c1` | 超时/行数上限收进 SQL 卡片头部，试运行只留图标 |
| `a64b1b1` | 试运行按钮去掉蓝色，改中性配色 |
| `4afe8df` | 超时/行数上限改行内就地编辑，去掉 popover 与加减控件 |

> ⚠️ **实现期间有 3 处偏离原计划，均已在下文就地标注并说明原因**：
> 1. 头部编辑方式：popover → **行内就地编辑**（见「决策 2 修订」）
> 2. 试运行配色：主色实心 → **中性无色相、无边框**（见「决策 3」）
> 3. 顶行子句范围：SELECT 类动词 → **并入 INSERT / UPDATE / DELETE**（见「实现时扩的两处范围」）

## 背景与目标

两处改动，都在数据银行的操作弹窗（`frontend/src/components/workbench/BankOpDialog.vue`）：

1. **SQL 格式化改成 Navicat 风格**：现有实现保留用户原有的换行、只做关键字大写 + 按括号深度重缩进。
   用户写一整行 SQL，点格式化还是一整行 —— 没有任何可读性改善。
2. **「超时(ms)」「行数上限」移进 SQL 卡片头部**，替换掉信息价值很低的「1 行」行数显示；
   同时把 `▶ 试运行` 的文字去掉，只留图标，让头部整体收紧。

## 现状核查结论

| 事项 | 结论 |
|---|---|
| 格式化实现 | `frontend/src/utils/sqlFormat.ts`，`formatSql(sql, keyword?)` |
| 现有行为 | 逐行处理 `sql.split('\n')`，**保留用户换行**，只重算缩进 + 关键字大写 |
| 为何不换行 | 无括号时 `depth` 全为 0，缩进无处施加，整条 SQL 保持一行 |
| 关键字来源 | 自带 `KEYWORDS` 表；宿主 `BankOpDialog` 通过 `utils/sqlTokens.ts` 动态 import Monaco 的 `sql` tokenizer 做二次判定 |
| 字面量/注释处理 | `scan()` 已标出代码区/字面量区/注释区，只在代码区改写 —— **这块必须保留** |
| 结构校验 | 括号或引号未闭合时返回 `{ok:false}`，调用方不动原文。**必须保留** |
| 测试 | `frontend/scripts/sql-format.test.mts`，`npm test` 里跑。文件头有硬性提示：改动后必须重跑，红了先判断是实现错还是断言错，**不要改断言迁就实现** |
| 「1 行」来源 | `BankOpDialog.vue:88` `<span class="cc-lines">{{ lineCount(opForm.sql_text) }} 行</span>` |
| 超时控件 | `BankOpDialog.vue:485` `<el-form-item label="超时(ms)">`，`min=100 max=30000 step=500` |
| 行数上限控件 | `BankOpDialog.vue:488` `v-if="opForm.op_type === 'db_query'"`，`min=1 max=1000` |
| 格式化按钮 tooltip | `BankOpDialog.vue:92` 文案「格式化：关键字大写 + 按括号缩进」—— 需同步改 |
| 卡片头插槽 | `CodeTemplateCard` 的 `#format` 插槽（类型名/行数/写入标签）与 `#actions` 插槽（按钮组） |

## 决策 1：格式化风格（方案 A —— 子句换行 + 缩进）

**已批准**：Navicat 经典风格，主子句各自顶行，字段列表换行缩进两格；JOIN / GROUP BY / HAVING /
UNION 等子句同样各占一行；短查询**无条件拆**，不按列数阈值区分。

目标输出示例（输入是一条压平的 SQL）：

```sql
SELECT
  p.id AS project_id,
  p.code AS project_code,
  p.name AS project_name,
  u.username AS owner_name
FROM
  projects p
  INNER JOIN users u ON u.id = p.owner_id
WHERE
  p.status = 'active'
  AND u.is_disabled = 0
GROUP BY
  p.id,
  p.code,
  p.name,
  u.username
ORDER BY
  p.created_at DESC
LIMIT 100
```

### 顶行子句（拆成独立行）

`SELECT` / `FROM` / `WHERE` / `GROUP BY` / `HAVING` / `ORDER BY` / `LIMIT` / `OFFSET` /
`UNION` / `UNION ALL` / `VALUES` / `SET` / `RETURNING`

### 其余子句（顶行后内容缩进两格，不额外拆行）

`INNER JOIN` / `LEFT JOIN` / `RIGHT JOIN` / `FULL JOIN` / `CROSS JOIN` / `JOIN` / `ON`（跟在
JOIN 后，同一行）/ `AND` / `OR` / `CASE ... WHEN` / `THEN` / `ELSE` / `END`

### 必须保留的既有约束

| 约束 | 原因 |
|---|---|
| `scan()` 标出代码区/字面量区/注释区，只在代码区改写 | 否则会把 `SELECT 'it''s a select'` 的字面量内容大写（改坏数据）、把 `-- select 1` 注释里的字大写（改坏注释文本） |
| 引号 / 括号 / 块注释未闭合时返回 `{ok:false}`，一个字都不动 | 结构坏了任何重排都可能把 SQL 改成另一条语句 |
| 方言覆盖：单引号（`''` 与 `\'`）、双引号与反引号标识符（`""` / `` `` ``）、`--` 与 `#` 行注释、`/* ... */` 块注释 | 三种支持的数据源方言（MySQL/PostgreSQL/SQLite）在这些词法上一致 |
| `keyword` 注入点保留（Monaco tokenizer 口径优先） | 抽成注入点是为了让本文件能被 node 类型剥离直接跑断言，不引 monaco |

### 与旧行为的差异（需要改测试断言的依据）

旧行为**保留用户换行**，新行为**主动拆行**。因此：

- 输入已手工排版好的多行 SQL，点格式化后会**进一步规范化**（拆成上面的标准形态），而不是保持原样。这是预期改进。
- 旧的「按括号深度缩进」逻辑（`depth[ln]`）**不再用于决定换行**，但仍需保留用于**计算每行的缩进层级**。

## 决策 2：卡片头部控件形态（方案 B —— 纯文本 + 点击才改）

**已批准**：`超时` 与 `行数上限` 在头部以**纯文本**展示（`超时 5000ms` / `行上限 100`），
点击时才弹出小输入框编辑。头部最干净，代价是多一次点击。

目标视觉：

```
SQL · 超时 5000 ms   行上限 100        ✎ ⧉ ⛶ ▶ AI
```

### 要点

| 项 | 决定 |
|---|---|
| 展示形态 | 纯文本，不是一直显示输入框 |
| 编辑方式 | **行内就地编辑**（⚠️ 实现时改了，见下方「决策 2 修订」）：点击原地换成输入框，失焦/回车提交、Esc 取消 |
| 原表单两项 | **删除** `BankOpDialog.vue:485` 与 `:488`，避免同一份值两处编辑 |
| 行数上限的条件 | 原 `v-if="opForm.op_type === 'db_query'"` **仍然保留** —— 实测切到 `http_request` 后整张卡换成 URL 卡，本就不含这两个 knob |
| 深色适配 | 头部卡是深色（#1e1e1e），输入框自配底 `#1a1a1a` / 字 `#e8e8e8` / 边框 `#8a8a8a` |
| tooltip 文案 | 格式化按钮改为「格式化：按子句换行缩进（Navicat 风格）」 |

### 决策 2 修订：popover → 行内编辑（实现时改）

原计划是「点击弹出小输入框（el-popover + el-input-number）」。实现后按反馈改成
**行内就地编辑**，理由三条：

1. **浮层遮挡**：popover 落在编辑器上方，盖住要点的地方；且点开后还得再点别处
   才收起，多一次操作。
2. **控件挤压**：`el-input-number` 的上下加减按钮挤掉数值；它内部也是 number
   输入，浏览器还会再叠一层原生 spinner。
3. **配色突兀**：浮层是浅色 UI，落在 `#1e1e1e` 深色卡上很跳。

改为：默认纯文本，点击原地换成**普通 `<input type="text" inputmode="numeric">`**
（不是 `el-input-number`，无任何附加控件），失焦/回车提交、Esc 取消。

### 行内编辑的实现约定

| 项 | 决定 | 原因 |
|---|---|---|
| 提交时机 | **只在 commit 时写回 `opForm`**，编辑期间改的是草稿 `knobDraft` | Esc 取消天然干净（草稿丢弃、原值未被触碰），不需要额外的回滚逻辑 |
| 边界处理 | 越界夹到 `[min, max]`；非数字输入直接放弃保留原值 | 避免把 `NaN` 写进表单 |
| 双重触发 | 失焦与回车会连着触发两次 | 由 `editingKnob` 已是 `null` 短路 |
| 聚焦/全选 | `nextTick` 后 `.select()` | 输入框是刚渲染的，不等 DOM 落位则全选会先于聚焦丢失 |
| 外层元素 | `<span role="button">` 而非 `<button>` | 编辑态里要放原生 input，嵌进 button 点击会冒泡、且 input 在 button 里语义上不合法 |
| 已删除的死代码 | `popTimeout` / `popMaxRows` / `.op-knob-row` / `.op-knob-label` | popover 方案整体废弃；`watch` 导入保留（文件内另有 2 处在用） |

## 决策 3：试运行只留图标 + 中性配色

**已批准**：头部的 `▶ 试运行` 去掉文字，只保留播放图标。**实现时又追加两条反馈：
去掉蓝色、去掉边框。**

| 项 | 决定 |
|---|---|
| 按钮形态 | `▶ 试运行` → 仅 `▶` 图标（`el-button` + `video-play` icon） |
| 可发现性补偿 | 图标按钮**必须**保留 tooltip：`runTip`（已有变量，直接绑到 icon 按钮上，不新写文案） |
| 配色 | **中性、无色相**。不用 `type="primary"`（蓝底白字在 `#1e1e1e` 上格外跳）；也不用 `plain`（浅蓝底 + 浅天蓝字实测仅 1.37:1，读不出来） |
| 主次线索 | 只剩两条：常态文字 `#ffffff`（对卡片底 16.67:1）比旁边 `.cc-btn` 的 `#d4d4d4`（11.25:1）亮一档；hover 才出 `rgba(255,255,255,.12)` 底 —— 辅助按钮 hover 只变色不换底，这个「手感」差异更容易被注意 |
| 边框 | 无。写 `1px solid transparent` 而非 `0`：直接删会让按钮比旁边 link 按钮窄 2px，视觉错位；transparent 占住盒子但不画线 |
| 外层 SPAN 包装 | 保留 | disabled 按钮不派发 `mouseenter`，拆掉 tooltip 就失灵 |
| 与 AI 按钮的一致性 | AI 按钮本就是「仅图标 + tooltip」形态，试运行改后与它一致 |
| loading 态 | `:loading="runLoading"` 保留；Element Plus 的 loading 替换图标位置，尺寸不变 |

### 头部最终视觉（db_query）

```
SQL · 超时 5000 ms   行上限 100        ✎ ⧉ ⛶ ▶ AI
```

### 头部最终视觉（http_request）

```
URL·0 行                                ✎ ⧉ ⛶ ▶ AI
```

> 注：实测切到接口请求后整张卡换成 URL 卡，超时/行上限这两个 knob 不在其中。

## 明确不做（YAGNI）

- 不引 SQL parser 库（现有注释已论证：引了也不准，且带来体积与维护成本）
- 不做「格式化策略」配置项（紧凑/展开/自定义阈值）
- 不动 `CodeTemplateCard` 组件本身 —— 它是通用卡片，`#format` / `#actions` 插槽已够用
- 不动 JSON / XML / HTML 那几处格式化（`ExampleEditor.vue` 已有各自实现且不受影响）
- 不为「1 行」找替代信息 —— 它就是要被替换掉的东西
- **不用浮层/弹层编辑**（⚠️ 实现时推翻）：见「决策 2 修订」，改为行内就地编辑

## 实现时扩的两处范围（原计划未列）

1. **`INSERT` / `UPDATE` / `DELETE` 也纳入顶行子句**。原计划只列了 SELECT 类动词。
   不加的话 `insert into t (a) values (...)` 会把 `INTO` 当成 SELECT 的内容缩进，
   形态明显不对（实测输出 `  INSERT INTO t (a)` —— 整个 INSERT 被缩进进 SELECT）。
   `INSERT INTO` 与 `DELETE FROM` 作为**一个**子句头顶行（Navicat 排版如此），
   `UPDATE` 的 `SET` 是它的子句，故 `SET` 也在集合里。
2. **子查询缩进按「列位置处的括号深度」算**，而不是行首深度。子查询的子句出现在
   行中间（`where id in (select ...)`），拿行首深度会让它按外层缩进。
   实测形态：内层 `SELECT` 与 `id IN (` 同级，内容再深一级。

## 测试不变量的替换

旧的**「行数守恒」**（格式化不增删行）与「主动拆行」规格**直接矛盾** —— 主动拆行
必然增行。已按批准的路径 A 替换为两条新不变量：

| 旧不变量 | 新不变量 |
|---|---|
| 行数守恒（`fmt(a).split('\n').length === a.split('\n').length`） | **顶行形态守恒**：输出里每个顶行子句都在行首第 0 列，内容行都缩进两格 |
| — | **幂等**：对输出再跑一次必须逐字相同 |

**字面量 / 注释 / 结构闭合 / 退化守卫四组断言一条未改** —— 它们才是这次真正要
保护的东西。断言总数 58 → 74（新增 24 条 Navicat 形态断言）。

## 验证方式

| 项 | 方式 | 实测结果 |
|---|---|---|
| 格式化逻辑 | `cd frontend && node --experimental-strip-types scripts/sql-format.test.mts` | 74/74 通过 |
| 整组回归 | `cd frontend && npm test` | 全绿 |
| 类型检查 | `cd frontend && ./node_modules/.bin/vue-tsc --noEmit` | 0 报错 |
| 格式化端到端 | 端口 5173；往 SQL 卡填 253 字符压平 SQL → 点 ✎ | 输出完整 Navicat 形态（SELECT/FROM/INNER JOIN/WHERE/AND/GROUP BY/ORDER BY/LIMIT 各占一行） |
| 行内编辑 | 默认 2 个纯文本 knob、0 个输入框；点击后行内展开并自动全选 | `type=text` `inputmode=numeric`，`focused=true`，底 `rgb(26,26,26)` 字 `rgb(232,232,232)` 边框 `rgb(138,138,138)` |
| 行内编辑边界 | 输入 `99999` + 回车 / 输入 `abc` + 回车 | 夹到上限 `30000`；非数字放弃、保留原值 `1000`（不写 NaN） |
| 试运行配色 | 取 computed style | `color rgb(255,255,255)`、`bg rgba(0,0,0,0)`、`borderColor rgba(0,0,0,0)` —— 无蓝无框；hover 规则已注册为 `rgba(255,255,255,0.12)` |
| 条件显示 | 切到接口请求 | 整张卡换成 URL 卡，不含这两个 knob |

## 风险

| 风险 | 缓解 |
|---|---|
| 拆行逻辑误伤子查询：`WHERE id IN (SELECT ...)` | 子句层级按**列位置处的括号深度**（`depthAt`）算，不按行首深度 |
| `UNION` 两侧各自有 FROM/WHERE，需在 UNION 之后重新计数 | UNION 作为顶行子句处理，缩进层级按括号深度走 |
| `CASE WHEN` 内的 `WHEN`/`THEN`/`ELSE`/`END` 误当顶行 | 这些**不在**顶行子句集合里，只做缩进不做顶行 |
| 关键字表缺词导致子句没被识别（如 `QUALIFY`、`WINDOW`） | 顶行子句用**显式小集合** `TOP_LEVEL`，不复用大而全的 `KEYWORDS` 表 —— 宁可漏拆也不错拆 |
| 同名词的列/表被误判为子句 | 限定名 `t.left` / `a.join`（词首紧跟 `.`）排除；`from_date` 由 tokenizer 切成一个完整词，自然不是子句 |
| Monaco tokenizer 判定与拆行判定口径不一致 | 拆行只认 `TOP_LEVEL` 小集合，keyword 注入点仍只用于「大写」判定，两者职责分开 |
| 试运行去掉文字后可发现性下降 | 必须保留 `runTip` tooltip（已有变量）+ 外层 SPAN 包装；主次靠更亮的文字（16.67:1 vs 11.25:1）与 hover 底色区分 |
| 图标按钮尺寸偏小难点中 | 与 ✎ ⧉ ⛶ 一致的 `size="small"`，靠 tooltip + 亮度差区分主次 |

## 实现中踩到并已修的坑（留档，避免重犯）

| 坑 | 症状 | 根因 |
|---|---|---|
| 顶行判定的 `continue` 被误删 | 每个词都被当子句，输出撕成逐词换行 | 编辑时漏删一行，靠**临时断言**（非 TOP_LEVEL 的词被 push 就 throw）抓出来 |
| `uppercaseWords` 用 `words[0].start` 当相对列号基准 | 段首不是词（`.`、`,`）时整体错位 | 改为全程用 raw 内**绝对**列号 |
| `!words.length` 分支（纯数字/纯符号行）还用旧缩进公式 | `select (\n1\n)` 的 `1` 缩进错一级 | 与顶行分支的层级算法必须一致 |
| 闭括号段按内容 +1 缩进 | `) e where f = 1` 缩进得比它闭合的括号还深，**破坏幂等**（第二遍回不去） | 内容段遇 `)` 开头要回退一级 |
| `opForm` 是 computed 不是 reactive | `vue-tsc` 报 4 处 `TS2339` | 脚本里必须 `opForm.value.x`；模板能写 `opForm.x` 是模板自动解包 |
