# SQL 格式化改为 Navicat 风格 + 卡片头部收敛 执行计划

> 说明：本文件是**执行计划**（brainstorming 阶段与 writing-plans 阶段已于 2026-09-30 合并完成，
> 三项设计决策均已获用户批准，故不再另写 spec 文件）。

日期：2026-09-30
状态：已批准，待实现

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
SQL · 超时 5000ms │ 行上限 100 │        ✎ ⧉ ⛶ │ ▶ 试运行  AI
```

### 要点

| 项 | 决定 |
|---|---|
| 展示形态 | 纯文本，不是一直显示输入框 |
| 编辑方式 | 点击该文本 → 弹出小输入框（`el-popover` 或 `el-input-number` 置于 popover 内） |
| 原表单两项 | **删除** `BankOpDialog.vue:485` 与 `:488`，避免同一份值两处编辑 |
| 行数上限的条件 | 原 `v-if="opForm.op_type === 'db_query'"` **仍然保留**，db_write 时头部不显示「行数上限」 |
| 写入类操作的头部 | db_write 时只剩「超时」，视觉偏空 —— 接受（原本「1 行」对它也无用） |
| 深色适配 | 头部卡是深色（#1e1e1e），`el-input-number` 默认白底刺眼 → 弹层内需要深色/中性样式 |
| tooltip 文案 | 格式化按钮的「格式化：关键字大写 + 按括号缩进」需同步改为描述新行为 |

## 决策 3：试运行只留图标（追加于决策 2 之后）

**已批准**：头部的 `▶ 试运行` 去掉文字，只保留播放图标。

| 项 | 决定 |
|---|---|
| 按钮形态 | `▶ 试运行` → 仅 `▶` 图标（`el-button` + `video-play` icon） |
| 可发现性补偿 | 图标按钮**必须**保留 tooltip：`runTip`（已有变量，直接绑到 icon 按钮上，不新写文案） |
| 尺寸 | 用与其他图标按钮（✎ ⧉ ⛶）一致的 `link` 样式以对齐，但**保留主色实心**——试运行是主操作，需要比辅助按钮更醒目 |
| 与 AI 按钮的一致性 | AI 按钮已经是「仅图标 + tooltip」形态（`BankOpDialog.vue:122-128`），试运行改后与它一致 |
| loading 态 | `:loading="runLoading"` 保留；Element Plus 的 loading 会替换图标位置，尺寸不变 |

### 头部最终视觉（db_query）

```
SQL · 超时 5000ms │ 行上限 100 │        ✎ ⧉ ⛶ │ ▶  AI
```

### 头部最终视觉（db_write）

```
SQL · 超时 5000ms │        ✎ ⧉ ⛶ │ ▶  AI
```

> 注：`▶` 为实心主色按钮，`✎ ⧉ ⛶` 与 `AI` 为 link 样式图标按钮。

## 明确不做（YAGNI）

- 不引 SQL parser 库（现有注释已论证：引了也不准，且带来体积与维护成本）
- 不做「格式化策略」配置项（紧凑/展开/自定义阈值）
- 不动 `CodeTemplateCard` 组件本身 —— 它是通用卡片，`#format` / `#actions` 插槽已够用
- 不动 JSON / XML / HTML 那几处格式化（`ExampleEditor.vue` 已有各自实现且不受影响）
- 不为「1 行」找替代信息 —— 它就是要被替换掉的东西

## 验证方式

| 项 | 方式 |
|---|---|
| 格式化逻辑 | `cd frontend && node --experimental-strip-types scripts/sql-format.test.mts`，断言按新行为更新（先判断是实现错还是断言错，不迁就实现） |
| 整组回归 | `cd frontend && npm test` |
| 类型检查 | `cd frontend && ./node_modules/.bin/vue-tsc --noEmit`（须排除工作区中他人未提交改动导致的既有报错） |
| 浏览器实测 | 端口 5173（唯一前端入口）；粘贴压平的 SQL → 点格式化 → 确认拆行形态；切换 db_write/db_query 确认「行数上限」条件显示；改超时/行数上限 → 保存 → 重开确认回填；hover 试运行图标确认 tooltip 仍给出说明 |

## 风险

| 风险 | 缓解 |
|---|---|
| 拆行逻辑误伤子查询：`WHERE id IN (SELECT ...)` | 子查询内括号深度 > 0，不在顶行子句集合的判定路径上；按括号深度决定缩进层级 |
| `UNION` 两侧各自有 FROM/WHERE，需在 UNION 之后重新计数 | UNION 作为顶行子句处理，缩进层级按括号深度走 |
| `CASE WHEN` 内的 `WHEN`/`THEN`/`ELSE`/`END` 误当顶行 | 这些**不在**顶行子句集合里，只做缩进不做顶行 |
| 关键字表缺词导致子句没被识别（如 `QUALIFY`、`WINDOW`） | 顶行子句用一个**显式的小集合**，而不是复用大而全的 `KEYWORDS` 表 —— 宁可漏拆也不错拆 |
| Monaco tokenizer 判定与拆行判定口径不一致 | 拆行只认上述显式小集合，keyword 注入点仍只用于「大写」判定，两者职责分开 |
| 试运行去掉文字后可发现性下降 | 必须保留 `runTip` tooltip（已有变量）；按钮保持实心主色，比其他 link 按钮更醒目 |
| 图标按钮尺寸偏小难点中 | 与 ✎ ⧉ ⛶ 图标按钮保持同样的 `size="small"`，靠 tooltip + 主色区分主次 |
