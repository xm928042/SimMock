# 操作编辑弹窗重构规格（2026-09-29）

> 目标：把「数据银行 → 操作」的编辑/新建弹窗改造成**调试闭环**——
> 写 SQL/配置 → 试运行 → 在统一预览里看结果 → 点值回填变量 → 保存。
> 覆盖 db_query 与 http_request 两种操作类型，交互口径完全对齐。
>
> 前置：[2026-09-27-preview-unify-design.md](2026-09-27-preview-unify-design.md)
> （`BodyPreviewBox` + `JsonTreeView` 已存在，本规格**复用不重造**）。

## 1. 背景与现状

### 1.1 现状问题

| # | 现状 | 问题 |
|---|---|---|
| C1 | 弹窗内**没有试运行**，试运行只在操作列表那一行（`DataBankDrawer.vue:50-55`） | 改 SQL 必须先保存才能验证，一次调试要「保存 → 试运行 → 改 → 保存」，脏数据还留在库里 |
| C2 | SQL 是裸 `el-input textarea`（`:156`） | 无语法高亮、无格式化、无行号；AI 生成的单行压缩 SQL 完全没法读 |
| C3 | 「试运行 / AI 生成 SQL」按钮浮在 textarea **框外**（`:160-165`） | 与代码区视觉割裂 |
| C4 | 「捕获规则」是术语（`:190`） | 用户视角这是"我要新建一个变量"，不是"配一条规则" |
| C5 | 变量行下方挂了一个**全局共用的** tester 卡片（`:201-217`） | 测试结果长在表单底部，与它测的那一行没有空间关系；还要手动粘样例 JSON |
| C6 | 捕获规则**只能写 JSONPath**，无法从结果里抠出一个字段的某一段 | 真实场景常见（`"token": "Bearer eyJ..."` 只要 JWT 本体） |
| C7 | AI 生成 SQL 是一次性弹窗，关掉即失忆 | 生成错了没法追问；无历史；`AIConversation` 表无 `op_id`，取不到"该操作上一次" |

### 1.2 已核实的技术前提（决定设计边界的事实）

| 事实 | 位置 | 对设计的影响 |
|---|---|---|
| `capture_values` **只认 JSONPath**，无正则分支 | `step_runner.py:966-1007` | 子串捕获必须扩后端（§5.2） |
| `run_http_request` 的 `body` 非 JSON 时是**原始字符串** | `step_runner.py:1911` | HTTP 侧对字符串跑 JSONPath 取不到子串 → 正则是刚需 |
| `run_operation` **只认已保存的 op_id** | `bank.py:520-565` | 草稿试运行必须新增 preview 接口（§5.1） |
| `AIConversation` 只有 `project_id + kind`，**无 op_id** | `ai_conversation.py:29-46` | 「该操作的上一次执行记录」需加列（§5.3） |
| `GET /ai/conversations?kind=sql` 与 messages 接口**已存在** | `ai_assist.py:739/763` | 历史记录零新增表，只缺 op_id 关联与前端接入 |
| `CodeTemplateCard` 已有 header/editor/**可折叠 preview** 三段结构 | `CodeTemplateCard.vue` | SQL/HTTP 输入框照它改造，不新造 |
| SQL 只读闸门/写闸门、行数红框预览、request_ctx 绑定 | `bank.py:583`、`bankWriteGuard.ts` | 预览接口必须**原样复用**这些守卫，不得另写一套 |

## 2. 目标与非目标

### 2.1 目标

1. 弹窗内可试运行**未保存的草稿**，不落库、不产生脏操作。
2. 试运行结果用**系统统一预览**（`BodyPreviewBox`：深底 + 行号 + ∨ 折叠 + JSON/XML/HTML/文本自适应）。
3. 预览里**点值回填** JSONPath；**拖选子串**额外生成正则。
4. 「捕获规则」→「新增变量」；每个变量行下方就地显示自己的求值预览。
5. SQL/URL/Headers/Body 改成 Code 卡，带格式化、语法高亮、可折叠预览区。
6. AI 面板：历史记录、清空、新开窗口、继续编辑、回填/回填并试运行。
7. db_query 与 http_request **两种类型口径完全一致**。

### 2.2 非目标

- 不改后端 `capture_rules` 字段名（存量兼容，只改界面文案）。
- 不改 `JsonTreeView` 的树渲染逻辑与配色 token。
- 不引入新的 UI 库；SQL 高亮用 Monaco 内置 `sql` 语言（已在依赖里，见 `TemplateEditor.vue`）。
- 不做 SQL 语句补全/方言感知（YAGNI）。
- 不改 mock 引擎的匹配逻辑。

## 3. 总体架构

```
┌─ 操作编辑弹窗（加宽到 960px）
│  ├─ 基础字段：名称 / 类型 / 数据源或 URL+方法
│  ├─ Code 卡 ×2（db: SQL 卡 │ http: 请求卡）
│  │    ├─ header: 类型标识 · 行数 │ ✎格式化 ⧉复制 ⛶放大 │ ▶试运行 ✦AI
│  │    ├─ editor: Monaco，SQL / JSON 语法高亮
│  │    └─ preview（可折叠，与响应体同款）
│  │         └─ PickableBodyBox（BodyPreviewBox + JsonTreeView）
│  │              └─ 叶子值可拾取 / 拖选子串 → emit 规则
│  │    ※ http 请求卡：URL/Headers/Body 编辑时**各自独立**、不合并成一个大编辑器；
│  │      ✎格式化作用于「当前聚焦的那一块」；▶ 与 ✦ 只有一份（卡头栏）
│  ├─ ✦ AI 面板（点 ✦ 就地展开，可收起）
│  │    ├─ 左：历史列（当前 op_id 的会话）
│  │    └─ 右：对话流 + 输入框 + 清空/新开窗口
│  ├─ 新增变量（每行：变量名 · 路径 · [正则?] · 测试 · 删除）
│  │    └─ 行内 BodyPreviewBox：该变量的求值结果
│  └─ 超时 / 行数上限 / 备注
```

### 3.1 组件边界

| 组件 | 职责 | 不做 |
|---|---|---|
| `BankOpDialog.vue`（**已由另一会话从 DataBankDrawer 抽出，本规格在其上改造**） | 弹窗骨架、Code 卡、变量表、AI 面板编排 | 不做树渲染、不做求值算法 |
| `PickableBodyBox.vue`（新增薄壳） | `BodyPreviewBox` + 拾取/拖选 + 规则推导 | 不做正则引擎、不自己渲染 |
| `JsonTreeView.vue`（**加 opt-in 能力**） | 叶子值 `data-jpath` 标注 + `pick`/`select-range` 事件 | 默认行为**一字不变**（其他 14 处调用零影响） |
| `utils/pickRule.ts`（新增） | 路径/子串 → `{path, regex}` 的纯函数 | 不碰网络 |

**关于组件归属**：`BankOpDialog.vue` 已被另一会话抽出（动机是前后置步骤的 ✏️ 要绕过
`el-drawer` 的 render 门独立挂载）。本规格**不重复抽取**，直接在该组件上改造。
`DataBankDrawer.vue` 已因此瘦身（原 834 行，减 514 行），本规格在其基础上继续。

**已知的既存实现要点**（实施时须保留，不得回退）：

- AI `conversation_id` 每次打开重置（否则给 A 生成完再编辑 B 会把 B 的需求续到 A 的会话）。
- 「用上次试运行结果填充」只在试运行的就是当前操作时出现（否则改 B 的规则却灌 A 的 JSON）。
- AI 未启用提示指向「项目设置 → AI 配置」（该 Tab 已平移出抽屉）。

**为什么 `JsonTreeView` 要 opt-in**：`JsonTreeView` 被 14+ 处复用（见 preview-unify 规格），
默认开启 `data-jpath` 会给所有调用点多出 N 个属性、拖选监听也会干扰日志/审计的正常选词。
用显式 prop（`pickable`，默认 `false`）保证零回归。

## 4. 交互设计

### 4.1 试运行（草稿预览）

- 入口：Code 卡头栏 **▶**。点击 → `POST /projects/{id}/bank-operations/preview`，
  body 传当前表单草稿（datasource_id + sql_text / http_* + capture_rules + timeout + max_rows + is_write + request_ctx）。
- 结果直接进 Code 卡的 preview 区（**不弹独立对话框**）。
- 错误（SQL 语法错、闸门拒绝、连接失败）**留在框内**红条，不弹 toast 覆盖。
- `is_write=true`：沿用 `bankWriteGuard.ts` + `bank-op-count` 流程，先红框显示影响行数，
  确认后才真跑。**不得跳过**。
- 预览区可折叠，折叠态记忆到 `localStorage`（与响应模板 `previewCollapsed` 同款）。

### 4.2 拾取与拖选回填

**单击叶子值**：
1. `JsonTreeView` 在 `pickable` 模式下给每个叶子行的值 span 加 `data-jpath`。
2. hover 时 `border-bottom: 1px dashed`，鼠标 `cursor: pointer`。
3. 鼠标移上去时，Code 卡 preview 区底部 note 条显示完整路径：
   `点击回填：$.rows[0].user_id`。
4. 点击 → emit `{ path: '$.rows[0].user_id', regex: null, value: 29 }`。

**拖选子串**（同一行值内）：
1. `mouseup` 时读 `window.getSelection()`。
2. 选区必须**完全落在同一个叶子 span 内**（用 `Range.commonAncestorContainer` 判定），
   否则忽略（跨行/跨括号选区语义不明，不猜）。
3. 选区等于整个值 → 退化成单击（纯 JSONPath，不写 regex）。
4. 否则按 §4.2.1 推导正则，emit `{ path, regex, value: 选中片段 }`。
5. note 条实时显示推导结果，用户**点「应用」才写入**——推导必然可能猜错，不自动落。

#### 4.2.1 子串 → 正则的推导规则

给定原值 `V`、选中片段 `S`（`S` 是 `V` 的真子串）：

```
prefix = V[0 : start(S)]        # 选中片段之前的部分
regex  = escape(prefix) 把连续空白折叠成 \s+  +  charClass(S)
```

`charClass(S)`：取 `S` 中出现的字符类别并集，生成最小字符类：

| S 的构成 | 生成 |
|---|---|
| 全是字母数字 | `[A-Za-z0-9]+` |
| 含 `-` `.` `=` `_` | `[\w\-\.=]+` |
| 其它 | 对 S 做 `re.escape` 后原样（保守，不瞎猜） |

- 无捕获组时补一个包裹组：`Bearer\s+([\w\-\.=]+)`。
- **正则一定可编辑、可清空**。清空 = 退化为纯 JSONPath。
- 推导结果永远在 note 条里展示，附「用整值」/「用这段」两个快捷切换。

**为什么不做「点整值自动加正则」**：整值就是 JSONPath 的语义，加正则只会让存量规则
全部变成"看起来更复杂但行为一样"的东西。

### 4.3 回填到哪一个变量（活动行）

多变量时的归属问题，用**活动行**解决：

- 变量表里**永远有一行是活动行**（蓝色左边框 + 淡蓝底 + 行首「▶」徽标）。
- 回填一律写入活动行。
- 切换活动行：鼠标点击任意变量行任意位置。
- 兜底：每行有「填到…」下拉，直接指定目标行（不必先点行）。
- 「＋ 新增变量」创建的新行**自动成为活动行**。
- 填完**不自动跳下一行**（自动跳对只改一行的人是意外；连续填充用「填到…」更快）。

> 明确否决的替代方案：
> - **点值后弹变量选择器**：填 5 个变量要点 10 次，且浮层把刚点的值遮住。
> - **HTML5 dragstart 拖到行**：一旦触发就**取消文本选区**，「拖选子串」直接做不到——
>   而子串是核心需求，手势不能二选一。

### 4.4 新增变量（每行就地测试）

- 行布局：`变量名 | 路径 | 正则(条件显示) | 填到… | 测试 | 删除`。
- **变量名推导**：拾取的值有字段名（JSONPath 最后一段）时，**预填为建议名**但允许改
  ——`$.rows[0].user_id` → `user_id`。回填到**空变量名**的行时用建议名；
  活动行已有名字则**不覆盖**。用户永远能看到并改。
- 点「测试」→ 用**当前草稿的试运行结果**（没有则提示先试运行）作为样例，
  调 `bank-jsonpath-test` 扩展接口求值。
- 结果就地长在**该行下方**：一个 `BodyPreviewBox`（统一 code 样式）。
  - 命中 1 个 → 绿色 tag「命中 1 个」+ 值树
  - 命中多个 → 黄色 tag「命中 N 个」+ 数组树
  - 0 命中 → 灰色 tag「无命中」
  - 请求中 → 行内 loading
- **删除底部那个全局 tester 卡片**（原 `DataBankDrawer.vue:201-217`，现位于
  `BankOpDialog.vue`），
  以及「样例 JSON」textarea、「用上次试运行结果填充」按钮——样例自动来自试运行。

### 4.5 SQL 格式化

- 头栏 **✎** 图标。
- 实现：`keyword 大写 + 缩进对齐`。**不引 SQL parser**（YAGNI，且引了也不准）。
  - 关键字表复用后端已认可的只读/写 SQL 词法（`step_runner.py:349-366` 同源口径）。
  - 格式化**永远可逆**：失败（无法识别/结构异常）时**不动内容**，只在框内红条报错。
- 格式化是**纯前端文本变换**，不调后端。

### 4.6 AI 面板

**生命周期**（4 态）：

| 态 | 触发 | 面板内容 |
|---|---|---|
| 关闭 | 初始 / 回填后 / 手动收起 | 无 |
| 新会话 | 首次点 ✦（该 op 无历史）/ 点「＋ 新开窗口」 | 空白输入框 |
| 上次记录 | 再次点 ✦（该 op 有历史） | 自动展开该 op 最近一次会话的完整消息流 |
| 历史浏览 | 点左侧历史项 | 只读该会话，可「继续编辑」接上 |

**历史列**：只列**当前操作**的会话（`op_id` 过滤）。新建操作 `op_id` 为空 → 列表为空。

**清空**：三个语义**分开命名**，不让一个「清空」背三种含义：

| 按钮 | 清掉 | 保留 | 可恢复 |
|---|---|---|---|
| 清空对话 | 当前会话消息（`DELETE /ai/conversations/{id}`，后端已有） | SQL、变量 | 否 |
| 清空试运行 | 预览区回到未试运行空态 | SQL、变量、AI 对话 | 是（再点 ▶） |
| 重置表单 | SQL + 变量 + 预览 + 关面板 | 库里已保存的操作（**二次确认**） | 否 |

**回填 / 回填并试运行**：

- `回填`：AI 的 SQL 写进上方编辑器 → 若已有非空 SQL **先弹覆盖确认** → 关闭面板。
- `回填并试运行`：回填 + 自动调 preview 接口 + 面板关闭（成功/失败都弹一次结果提示）。
- 两者都**同时回填 AI 的 `capture_suggestions`** 到变量表（变量名冲突时跳过并提示，
  不静默覆盖）。
- 面板关闭**不影响**已写入的 SQL 与变量。

**继续编辑**：输入框 `⌘/Ctrl + Enter` 发送；透传 `conversation_id` 续用上下文。

## 5. 后端改动

### 5.1 新增草稿预览接口

```
POST /api/v1/projects/{project_id}/bank-operations/preview
```

请求体 = `OperationCreate` 的全部字段（不落库），响应 = 现有 `OperationRunResult`
（`{op_type, result, capture}`）。

**守卫次序必须与 `run_operation`（`bank.py:520-565`）逐项一致**：

```
1. 权限        ProjectDep（require_member，公开项目可读）
2. payload 校验 _validate_operation_payload（db 必选源+SQL；http 必选 URL）
3. 写守卫      is_write 仅自建源（preset_id 非空即 400）
4. 占位检查    _require_binds（SQL 含 :request.* 无人绑 → 400 点名缺哪个）
5. 授权        db: check_datasource_access（预设源需项目+个人授权）
6. 执行        execute_operation(内存构造的 BankOperation, datasource, binds)
7. 捕获        capture_values(result, payload.capture_rules)
```

**关键实现约束**：

- **不构造 ORM 实例入 session**。用 `SimpleNamespace`/轻量 dataclass 承载字段，
  喂给已有的 `execute_operation`——它只读 `op.xxx` 属性，不碰 session。
  避免草稿被 `session.add` 意外落库。
- 4 条测试钉住次序：`test_preview_guards_precede_placeholder_400`、
  `test_preview_preset_write_400_before_bind_check`、
  `test_preview_no_db_write_on_validation_error`、`test_preview_http_skips_bind_check`。
- HTTP 分支不吃 `request_ctx`（无 `:request.*` 概念），不查占位——与 `run_operation` 同。

### 5.2 capture_rules 扩可选 regex

`CaptureRule`（`schemas/bank.py:15-18`）加**可选**字段：

```python
regex: str | None = Field(None, max_length=500, description="可选：对 path 取到的字符串再跑一次正则，取第 1 个捕获组；无捕获组取整个匹配")
```

`capture_values`（`step_runner.py:966`）的求值顺序：

```
1. 现有 JSONPath 分支（path 非空）→ values
2. regex 非空：
     - values 必须全部是 str，否则 400「正则只能作用于字符串」
     - 对每个 str 跑 re.search(regex)；无捕获组取 group(0)，有则取 group(1)
     - 命中 0 → None（与现有"未命中"口径一致）
3. 仍无 regex → 现有 0/1/多 命中逻辑一字不动
```

- **regex 非法** → `BAD_REQUEST` 点名是哪个变量（与现有 path 非法的处理同款）。
- **ReDoS 防护**：`re.search` 无超时。捕获值上限已有（HTTP body 1MB 截断、
  DB 行数上限），但嵌套量词仍可能拖慢。**加 `len(value) <= 100_000` 硬上限**，
  超限直接 400「值过长，不支持正则捕获」——不引入 regex 超时库（YAGNI）。
- **存量零影响**：`regex` 不填 = 行为逐字不变。`capture_rules` 存量数据无此字段，
  pydantic 默认 `None`。

### 5.3 AIConversation 加 op_id

```python
op_id = Column(Integer, ForeignKey("mockplat_bank_operations.id", ondelete="CASCADE"),
               nullable=True, index=True)
```

- 可空 + 索引。MySQL 加列不锁表；`downgrade` 直接 drop。
- `SqlAssistRequest` 加**可选** `op_id`；`sql_assist` 落库时写入。
- `list_ai_conversations` 加**可选** `op_id` 查询参数：给了就过滤，不给保持现状
  （前端历史列传 op_id，其它调用方零影响）。
- **新建操作的 op_id 为空**：首次点 ✦ 时前端把当前 `opForm.id`（可能是 undefined）
  传上去；保存操作后，前端把返回的 id 补写进该会话（或下次请求带新 id）。
  简化：前端在保存成功后，若本地记着待绑定的 conversation_id，额外发一次
  `PATCH /ai/conversations/{id}` 绑定 op_id。**该接口不存在，需新增**
  （`PATCH .../conversations/{id}`，body `{op_id}`，只允许同项目内绑定）。
- **表结构三处同步**（AGENTS.md 强制）：`models/ai_conversation.py`、
  `alembic/versions/NNNN_*.py`（upgrade/downgrade 可逆，临时库试跑）、
  `mockapi_schema.sql`。

### 5.4 扩展 bank-jsonpath-test

现有 `test_jsonpath`（`bank.py:329`）加**可选** `regex` 字段，返回值加 `matched: bool`，
让前端能区分「0 命中」与「正则非法」两种失败。

## 6. 前端改动

### 6.1 改动文件

| 文件 | 改动 |
|---|---|
| `components/workbench/BankOpDialog.vue` | **已存在**（另一会话抽出）→ 本次改造：Code 卡 / 变量表 / AI 面板 |
| `components/common/PickableBodyBox.vue` | **新增**（薄壳：BodyPreviewBox + 拾取/拖选） |
| `components/common/JsonTreeView.vue` | **加** `pickable` prop（默认 false）+ `data-jpath` + 两个事件；默认路径**一字不改** |
| `utils/pickRule.ts` | **新增**（路径/子串 → 规则的纯函数，含 `charClass` 推导） |
| `utils/sqlFormat.ts` | **新增**（关键字大写 + 缩进，失败抛错不改内容） |
| `components/workbench/BankOpDialog.vue` | **改造**（已存在）：Code 卡 / 变量表 / AI 面板 / **删除**底部全局 tester 卡片与相关 state（`testerPath`/`testerSample`/`testerResult`/`testerRunning`/`fillTester`/`fillTesterFromRun`/`onTestPath`） |
| `api/bank.ts` | 加 `previewOperation`、`testJsonPath` 扩展参数 |
| `api/ai.ts`（或 bank.ts 内） | 加 `getSqlConversations(op_id)`、`bindConversationOp` |
| `docs/user-manual.md` | 同步（见 §9） |

### 6.2 JsonTreeView 的 opt-in 改动

```ts
// 新增 props（默认值保持现状行为）
pickable?: boolean        // 默认 false
```

`pickable=true` 时：

- 叶子行 `primitiveVNode` / 文本行的 span 加 `data-jpath="$.a.b[0]"`。
  JSONPath 由内部已有的 `path`（`walkJson` 一直在传，形如 `/rows/0/user_id`，
  段已 `encodeURIComponent`）转换而来，**不新增路径计算逻辑**。
- `@mouseup` 在 `pickable` 时才注册，监听选区；非 pickable 时**不注册监听**
  （日志/审计页的正常选词不受影响）。
- emit `pick({ path, value })` 与 `pick-range({ path, selected, value })`。

**注意**：`data-jpath` 只加在叶子（原始值）上。容器行不加——点容器没有"取值"语义。

## 7. 安全与性能

1. **XSS**：预览文本全部经 `JsonTreeView`（树分支 vnode 渲染，text 分支先 escapeHtml）。
   本次**不新增任何 `v-html`**。`data-jpath` 是属性绑定，值来自内部路径计算，
   非用户输入，但仍走 Vue 属性转义。
2. **正则 ReDoS**：`re.search` 前置 `len(value) <= 100_000` 硬拒（§5.2）。
3. **SSRF**：HTTP 侧走 `run_http_request` 既有逻辑（钉 IP + 私网拒绝），
   预览接口**不得**另写 httpx 调用。预览接口与 `run_operation` 同一函数。
4. **草稿不落库**：预览接口不 `session.add`。测试
   `test_preview_does_not_persist_operation` 断言预览后 `list_operations` 数量不变。
6. **草稿写操作的红框**：`is_write=true` 的草稿**没有 op_id**，而 `bank-op-count`
   现签名收的是 `op_id`，**无法直接用于草稿**。解法：preview 请求体加**可选**
   `confirm_write: bool = false`。
   - `confirm_write` 缺省/假 → 写操作**只跑 `derive_count_sql` 计数**（复用
     `derive_count_sql`，与 `bank-op-count` 同一实现、同一句文案），返回
     `{need_confirm: true, affected_rows: N}`，**不执行任何写语句**。
   - 弹窗收到 `need_confirm` → 弹红框 → 用户确认 → **重发同一请求**带
     `confirm_write: true` → 这次才真执行。
   - **不存在"先执行再问"的窗口**；测试
     `test_preview_write_requires_confirm` 断言未确认时数据库**零写入**。
5. **性能**：`JsonTreeView` 的 1MB/5000 节点/100 层/5000 行上限**全部沿用**。
   拖选监听是单个容器级 `mouseup`（非每节点），O(选区)。
   正则推导是纯字符串操作，无回环。
6. **迁移可逆**：alembic 迁移临时库试跑 upgrade→downgrade→upgrade 三轮。

## 8. 错误文案（vendor-neutral，逐条钉住）

| 场景 | 文案 | 禁止 |
|---|---|---|
| 草稿缺数据源 | `请先选择数据源` | 不出现内部字段名 |
| 草稿缺 SQL | `请先填写 SQL` | — |
| SQL 闸门拒绝 | 沿用 `validate_readonly_sql` 原文 | 不改写、不吞掉 |
| 占位未绑 | 沿用 `_require_binds` 原文（点名缺哪个） | 不简化成「参数错误」 |
| 写操作红框 | 沿用 `derive_count_sql` / `bank-op-count` 原文 | — |
| 草稿写操作待确认 | `将影响 {N} 行，确认执行？` | 不显示「已执行」 |
| 正则非法 | `变量 {var} 的正则非法：{regex}（{err}）` | 不抛 500 |
| 正则作用非字符串 | `变量 {var} 取到的是 {type}，正则只能作用于字符串` | — |
| 正则值过长 | `变量 {var} 的值超过 100KB，不支持正则捕获` | — |
| 无试运行结果就点测试 | `请先点试运行，拿到结果后再测试变量` | — |
| 回填覆盖已有 SQL | `当前 SQL 非空，回填会覆盖它。继续？` | — |
| 变量名冲突 | `变量 {name} 已存在，已跳过` | 不静默覆盖 |
| AI 未启用 | 沿用现有「AI 助手未启用」文案 | — |
| 历史为空 | `这个操作还没有 AI 记录` | 不显示空白框 |

**硬性**：不整页倾倒堆栈、不出现 `500`、不出现英文异常类名。

## 9. 手册同步（AGENTS.md 强制）

`docs/user-manual.md` 数据银行章节：

- 「捕获规则」全部改称「新增变量」，并说明它就是捕获规则（避免老用户找不到）。
- 新增：草稿试运行（不用保存就能跑）、点值回填、拖选子串生成正则、活动行。
- 新增：SQL 格式化。
- 新增：AI 面板的历史/清空/新开窗口/回填。
- 新增一节：预览区统一形态（指向 2026-09-27 规格已写的那节）。

## 10. 验收（DoD 三关）

### 10.1 质疑者审计（逐项写"已核查"/"已修"）

- **协议/语义**：预览接口与 `run_operation` 的守卫次序逐项比对，4 条测试钉住。
- **安全**：SSRF 复用 `run_http_request` 无新调用点；ReDoS 有长度上限；
  预览接口不落库有测试；无新增 `v-html`。
- **存量兼容**：`regex` 可选、`op_id` 可空、JsonTreeView 默认行为不变——
  三者都要有回归测试证明老数据行为一致。
- **前后端契约**：`CaptureRule` 加字段不破坏既有请求（可选）；
  `list_ai_conversations` 加可选参数不破坏既有调用。
- **错误文案**：逐条比对 §8。
- **迁移可逆**：临时库 upgrade→downgrade→upgrade。

### 10.2 实际验证

- 后端（**必须用 MySQL**，AGENTS.md 硬性要求：sqlite 会漏掉 `NULLS LAST`、
  保留字裸写、`is_(True)` 三类已实证过的问题）：
  ```
  cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
    .venv/bin/pytest tests/test_bank.py tests/test_bank_preview.py tests/test_ai_assist.py -q
  ```
- 迁移：临时库 `mockapi_mig_test` 试跑 `upgrade → downgrade → upgrade` 三轮
- 前端：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净
- 浏览器：**5173 端口**（AGENTS.md 硬性：唯一前端入口，禁止 worktree 另起端口）
  逐点验收，`db_query` 与 `http_request` 各走一遍全流程；结论必须写明访问端口

### 10.3 测试工程师测试（≥5 个边界用例）

等价类/边界值，覆盖矩阵之外至少：

1. **脏数据**：HTTP body 返回 `<script>alert(1)</script>` → 预览不执行（XSS）
2. **空值**：SQL 返回 0 行；HTTP 204 无 body → 预览空态、点值无反应不报错
3. **正则边界**：`regex` 空串 / 超长(>500) / 嵌套量词 `(a+)+$` 遇 100KB 'a' /
   捕获组不存在 / 多个捕获组取第 1
4. **非字符串**：`$.body.count` 是数字却配了 regex → 明确 400 而非静默跳过
5. **截断**：HTTP body > 1MB → 截断标记 + 正则对截断后的值求值
6. **跨协议串扰**：Content-Type 说 json 但正文是 HTML → 嗅探以内容为准
7. **写操作**：草稿 is_write=true 未过红框 → **拒绝执行**（不是静默只读）
8. **预览不落库**：连续预览 10 次后 `list_operations` 数量不变
9. **JSONPath 特殊键**：key 含 `.` / 空格 / 中文 → `data-jpath` 正确转义与还原
10. **折叠重排**：拖选过程中折叠状态变化 → 不误报

## 11. 改动文件清单

**新增**：
- `backend/alembic/versions/NNNN_ai_conversation_op_id.py`
- `frontend/src/components/common/PickableBodyBox.vue`
- `frontend/src/utils/pickRule.ts`
- `frontend/src/utils/sqlFormat.ts`
- `backend/tests/test_bank_preview.py`
- `docs/superpowers/specs/2026-09-29-op-edit-dialog-design.md`（本文件）

**修改**：
- `backend/app/models/ai_conversation.py`
- `backend/app/schemas/bank.py`（CaptureRule + regex）
- `backend/app/schemas/ai.py`（SqlAssistRequest + op_id）
- `backend/app/routers/bank.py`（preview 接口、test_jsonpath 扩 regex）
- `backend/app/routers/ai_assist.py`（op_id 落库、查询参数、绑定接口）
- `backend/app/services/step_runner.py`（capture_values 正则分支 + 长度上限）
- `frontend/src/components/common/JsonTreeView.vue`（pickable opt-in）
- `frontend/src/components/workbench/BankOpDialog.vue`（改造：Code 卡/变量表/AI 面板/删 tester）
- `frontend/src/components/workbench/DataBankDrawer.vue`（仅在需要时同步引用）
- `frontend/src/components/workbench/CodeTemplateCard.vue`（可能微调：SQL 卡复用；
  若现有 padding/圆角与 SQL 卡不冲突则**不改**）
- `backend/tests/test_bank.py`（补 capture regex 回归 + 存量兼容断言）
- `frontend/src/api/bank.ts`、`frontend/src/api/ai*.ts`
- `mockapi_schema.sql`
- `docs/user-manual.md`
