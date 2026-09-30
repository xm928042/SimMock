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
| C1 | 弹窗内**没有试运行**，试运行只在操作列表那一行 | 改 SQL 必须先保存才能验证，一次调试要「保存 → 试运行 → 改 → 保存」，脏数据还留在库里 |
| C2 | SQL 是裸 `el-input textarea` | 无语法高亮、无格式化、无行号；AI 生成的单行压缩 SQL 完全没法读 |
| C3 | 「试运行 / AI 生成 SQL」按钮浮在 textarea **框外** | 与代码区视觉割裂 |
| C4 | 「捕获规则」是术语 | 用户视角这是"我要新建一个变量"，不是"配一条规则" |
| C5 | 变量行下方挂了一个**全局共用的** tester 卡片 | 测试结果长在表单底部，与它测的那一行没有空间关系；还要手动粘样例 JSON |
| C6 | 捕获规则**只能写 JSONPath**，无法从结果里抠出一个字段的某一段 | 真实场景常见（`"token": "Bearer eyJ..."` 只要 JWT 本体） |
| C7 | AI 生成 SQL 是一次性弹窗，关掉即失忆 | 生成错了没法追问；无历史；`AIConversation` 表无 `op_id`，取不到"该操作上一次" |

> 现状代码位置：`BankOpDialog.vue:45-108`（已由另一会话从 `DataBankDrawer.vue` 抽出）。
> 初版规格里引用的 `DataBankDrawer.vue:50-55/156/160-165/190/201-217` 已随抽取失效。

### 1.2 已核实的技术前提（决定设计边界的事实）

| 事实 | 位置 | 对设计的影响 |
|---|---|---|
> **行号更正说明**：本表初版有数处行号偏移（`capture_values` 实际在 1031-1072 而非 966；
> `run_http_request` 在 1928 而非 1911），已按审计更正；**事实本身全部属实**。

| 事实 | 位置 | 对设计的影响 |
|---|---|---|
| `capture_values` **只认 JSONPath**，无正则分支 | `step_runner.py:1031-1072` | 子串捕获必须扩后端（§5.2） |
| `run_http_request` 的 `body` 非 JSON 时是**原始字符串** | `step_runner.py:1915-1917` | HTTP 侧对字符串跑 JSONPath 取不到子串 → 正则是刚需 |
| `run_operation` **只认已保存的 op_id** | `bank.py:520-565` | 草稿试运行必须新增 preview 接口（§5.1） |
| `AIConversation` 只有 `project_id + kind`，**无 op_id** | `ai_conversation.py:34-48` | 「该操作的上一次执行记录」需加列（§5.3） |
| `GET /ai/conversations?kind=sql` 与 messages 接口**已存在** | `ai_assist.py:739/763` | 历史记录零新增表，只缺 op_id 关联与前端接入 |
| `CodeTemplateCard` 是 **26 行纯 slot 外壳**，只有 1 个 header slot + 1 个 editor slot | `CodeTemplateCard.vue` | SQL 单编辑器可直接复用；**http 三编辑器不兼容**（见 §4.7） |
| `execute_operation` 读的 op 属性**不止规格初版列的 5 个** | `step_runner.py:2079-2113` | `op_type`/`name`/`id` 均被读，缺任一即 500（§5.1） |
| `_require_binds` 的位置是**承重**的 | `bank.py:507-510` docstring 明文 | 守卫次序不可重排（§5.1） |
| `check_datasource_access` 对**自建源直接放行** | `step_runner.py:2039-2041` | preview 权限模型需单独裁决（§5.1） |
| `derive_count_sql` 对 **INSERT 直接 400** | `step_runner.py:1002-1004` | 草稿 INSERT 需 `count_unavailable` 分支（§5.1） |
| `JsonTreeView` **仅由 `BodyPreviewBox` 单点引入**（9 个组件消费 BodyPreviewBox） | `BodyPreviewBox.vue:17` | 回归面远小于初版假设的「14+ 处」（§6.2） |
| `walkJson` 的 path **不可逆**成 JSONPath | `JsonTreeView.vue:381,505` | 必须新增结构化元数据（§4.2、§6.2） |
| SQL 只读闸门/写闸门、行数红框预览、request_ctx 绑定 | `bank.py:583`、`bankWriteGuard.ts` | 预览接口必须**原样复用**这些守卫，不得另写一套 |

## 2. 目标与非目标

### 2.1 目标

1. 弹窗内可试运行**未保存的草稿**，不落库、不产生脏操作。
2. 试运行结果用**系统统一预览**（`BodyPreviewBox`：深底 + 行号 + ∨ 折叠 + JSON/XML/HTML/文本自适应）。
3. 预览里**点值回填** JSONPath；**拖选子串**额外生成正则。
4. 「捕获规则」→「新增变量」；每个变量行下方就地显示自己的求值预览。
5. SQL/URL/Headers/Body 改成 Code 卡，带格式化、语法高亮、可折叠预览区。
6. AI 面板：历史记录、清空、新开窗口、继续编辑、回填/回填并试运行。
7. db_query 与 http_request **两种类型口径完全一致**（含拾取能力，见 §4.7.1 的口径裁决）。

### 2.2 非目标

- 不改后端 `capture_rules` 字段名（存量兼容，只改界面文案）。
- 不改 `JsonTreeView` 的树渲染逻辑与配色 token。
- **不引入新的 UI 库。** SQL 高亮的实现方式见 §4.8
  （初版这里写「用 Monaco 内置 `sql` 语言，已在依赖里」——**该断言不成立**：
  `TemplateEditor.vue:36-39` 明写「所有 language contrib 挂在主入口，`editor.api`
  只是 namespace 本身」，`:513` 只 import `editor.api`；内置 `sql` tokenizer 在
  `basic-languages/sql/sql.contribution`，当前 import 策略**拿不到**。
  需动态 import 它或自写 Monarch。）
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

**为什么 `JsonTreeView` 要 opt-in**：`JsonTreeView` **仅由 `BodyPreviewBox` 单点引入**
（`BodyPreviewBox.vue:17`），9 个组件消费 `BodyPreviewBox`。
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
   **数据来源见 §4.2.0（初版说"复用已有 path"是错的，此处是设计返工）**。
2. hover 时 `border-bottom: 1px dashed`，鼠标 `cursor: pointer`。
3. 鼠标移上去时，Code 卡 preview 区底部 note 条显示完整路径：
   `点击回填：$.rows[0].user_id`。
4. 点击 → emit `{ path: '$.rows[0].user_id', regex: null, value: 29 }`。

#### 4.2.0 路径元数据：必须新增，不能从 `walkJson` 的 path 反推

`walkJson` 现有的 path（`JsonTreeView.vue:381`）是**为折叠状态服务的字符串**
（`caret: path`），目标只是「唯一标识一个节点」，**不是可逆的 JSONPath 编码**。
初版声称「可复用它零成本生成 JSONPath」，实测不成立：

| 问题 | 证据 | 后果 |
|---|---|---|
| **数组下标与对象键不可区分** | `:381` 两者走同一分支同一编码 | `/rows/0/user_id` 对 `{rows:[…]}` 和 `{rows:{"0":{…}}}` **完全相同** |
| **`.` 未被 `encodeURIComponent` 编码** | JS 不编码 `.` `[` `]` | `{"user.id":1}` → `$.user.id` 指向另一个节点 |
| **根路径为空** | `:505` 根传 `''` | 必须映射成 `$` 而非 `$.` |
| **`FlatLine` 根本没有 `path` 字段** | `:287-294`；叶子行 `caret: null`（`:325`） | 叶子 path **当场被丢弃**，连字符串都拿不到 |

用 `jsonpath_ng`（即 `step_runner.py:35` 用的库）实测：

```
'$.rows[0].user_id'       -> [29]                ✅
'$.rows.0.user_id'        -> []                  ⚠️ 解析成功、零命中、无报错
"$['rows'][0]['user.id']" -> ['x']               ✅
'$'                       -> [整个根]            ✅
'$.0'                     -> ['objkey0']         ⚠️ 与数组下标 0 歧义
```

**最坏后果是静默错误而非报错**：`$.rows.0.user_id` 零命中 →
`capture_values:1066-1067` 把它变成 `bank[var] = None` → 用户看到「变量 = null」，
**没有任何错误提示**。

**修法（设计层返工，不是加个转换函数）**：

1. `FlatLine` 加两个字段：`path: string` + `isArr: boolean`。
   `walkJson` 里 `isArr` 现成（`:334`），在构造每一行时写入，**叶子行必须写**。
2. JSONPath 生成规则**写死并测死**（`utils/pickRule.ts::toJsonPath`）：

   | 情形 | 输出 |
   |---|---|
   | 根（path 为 `''`） | `$` |
   | 数组下标（`isArr`） | `[i]` |
   | 键匹配 `^[A-Za-z_][A-Za-z0-9_]*$` | `.key` |
   | **其余一律**（含 `.` 空格 CJK 数字开头的键） | `['key']` bracket-quoted |

   bracket-quoted 已被 `jsonpath_ng` 实测支持（含 CJK、空格、`.`）。
3. 数字开头的键（`{"0abc": 1}`）走 bracket 规则，**不与数组下标混淆**。
4. 容器行**不加** `data-jpath`（点容器没有"取值"语义）。

**顺带**：`BodyPreviewBox.vue:11` 硬编码 `<json-tree-view :text :format>`，
**没有 `pickable` 也不透传**。初版把 `PickableBodyBox` 说成"BodyPreviewBox 的薄壳"
却没把 `BodyPreviewBox.vue` 列进改动清单 —— **薄壳打不开拾取**。
修正：`BodyPreviewBox` 加 `pickable` prop 并透传（§6.1 已补进清单）。

#### 4.2.1 拖选子串：坐标系是错的（初版设计缺陷）

`JsonTreeView.vue:297`：

```ts
if (typeof v === 'string') return h('span', { class: 'jk-str' }, JSON.stringify(v))
```

字符串叶子渲染的是 **`JSON.stringify(v)`：带首尾双引号 + JSON 转义**。
而 `window.getSelection()` 的 `anchorOffset/focusOffset` 是**渲染文本**的偏移。
**渲染坐标 ≠ 原值坐标。**

算一遍（`V = "Bearer eyJabc"`）：

- 渲染文本 = `"Bearer eyJabc"`，引号占 index 0
- 用户选中 `eyJabc` → `anchorOffset = 8`
- 初版的 `prefix = V[0:8]` = `Bearer e`（8 字符）—— **错**，正确 prefix 是 `Bearer `（7 字符）
- 差一位，且**错在 prefix 上** → 正则写成 `Bearer e([\w\-\.=]+)`，对原串匹配失败

**更糟的是非线性**（含转义时偏移映射不是常量平移）：

- `V = "line1\nline2"`（真实换行，11 字符）→ 渲染 `"line1\nline2"`（12 可见字符）
- `V = '说"好"'`（4 字符）→ 渲染 `"说\"好\""`（8 可见字符）

**修法**：

1. **限制适用范围**：**仅当叶子是字符串、且渲染文本 === `JSON.stringify(V)` 时**
   才做偏移推导。数字/布尔/null 走单击路径，**不支持拖选**
   （`String(123) === JSON.stringify(123)` 恰好成立，但布尔/null 同理无拖选价值）。
2. 新增纯函数 `renderedToSourceOffsets(rendered, original): number[]`，
   逐字符构建「渲染索引 → 原值索引」映射（增量解码 JSON 字符串字面量），
   放 `utils/pickRule.ts`，配 `.mts` 断言。
3. **判定式也要换**：初版说「用 `Range.commonAncestorContainer` 判定选区落在同一
   叶子 span 内」—— 错。一行里值 span 只是**三个兄弟之一**
   （`labelVNodes` 的 key+冒号 + `primitiveVNode` 的值 + `commaNode` 的逗号，
   `JsonTreeView.vue:325-329`），任何触及兄弟的选区 `commonAncestorContainer` 都是
   **行级外层 span**。正确判定：`range.startContainer` 与 `range.endContainer`
   **都在那个 `data-jpath` span 内部**，`startOffset/endOffset` 相对它。

#### 4.2.2 子串 → 正则的推导规则（在 §4.2.1 的坐标系前提下）

> ⚠️ 本节的推导规则**已由 `2026-09-30-capture-regex-anchor-design.md` §3.2 取代**：
> 加了首尾锚 `^…$`、捕获组吞并同类字符、以及「容错 / 精确」两种模式。
> 下面这条 `escape(prefix) + charClass(S)` 里 prefix 在捕获组**外**，永远不会进值
> —— `viewer1` 里框 `iewer1` 只能抠到 `iewer1`，开头的 `v` 被丢掉（该规格 §2 的 D1）。
> 保留本节原文只为记录推导链的来路。

给定原值 `V`、选中片段 `S`（经偏移映射后回原值坐标，`S` 是 `V` 的真子串）：

```
prefix = V[0 : start(S)]
regex  = escape(prefix) 把连续空白折叠成 \s+  +  charClass(S)
```

`charClass(S)`：

| S 的构成 | 生成 |
|---|---|
| 全是字母数字 | `[A-Za-z0-9]+` |
| 含 `-` `.` `=` `_` | `[\w\-\.=]+` |
| 其它 | 对 S 做 `re.escape` 后原样（保守，不瞎猜） |

- 无捕获组时补一个包裹组：`Bearer\s+([\w\-\.=]+)`。
- **正则一定可编辑、可清空**。清空 = 退化为纯 JSONPath。
- 推导结果永远在 note 条里展示，附「用整值」/「用这段」两个快捷切换，
  用户**点「应用」才写入**。
- **`truncated` 为真时禁用拖选**（前缀是按截断后文本算的，见 §4.7）。

**为什么不做「点整值自动加正则」**：整值就是 JSONPath 的语义，加正则只会让存量规则
全部变成"看起来更复杂但行为一样"的东西。

### 4.3 回填到哪一个变量（活动行）

多变量时的归属问题，用**活动行**解决：

- 变量表里**永远有一行是活动行**（蓝色左边框 + 淡蓝底 + 行首「▶」徽标）。
- 回填一律写入活动行。
- 切换活动行：鼠标点击任意变量行任意位置。
- ~~兜底：每行有「填到…」下拉，直接指定目标行（不必先点行）。~~
  > **已追认改为「活动行选择器」**（2026-09-29，任务 8 实现时）：初版写的是
  > 每行一个「填到…」下拉，实现改成了每行末尾一个**活动行选择器**（显示的都是
  > 同一个活动行值，看着冗余）。追认理由：①「目标行」是弹窗级状态，每行各存
  > 一份会产生 N 份互不同步的影子状态，改一处别的行不跟着变，反而更易填错；
  > ②键盘可达性两条设计下都存在（上下键在行上，不依赖下拉）；③它是唯一能让
  > 「当前目标」在每行都可见的形式。**保留本行是为记录这次追认** ——
  > 后续维护者不应以为这是随手改的。
  >
  > **已整列移除**（2026-09-30，用户直接要求）：变量表从 5 列变 4 列
  > （`变量名 | 路径 | 正则 | 操作`），`grid-template-columns` 同步去掉 `108px` 那一档。
  > 移除理由：它绑的是**全局** `activeRule`，**每行渲染同一个值** —— 界面上像
  > 「这一行的落点是…」，实际是弹窗级状态，既冗余又误导（②已经承认它冗余）。
  > 而它唯一的站得住的理由是「键盘用户唯一的显式入口」——**那条追认理由到期了**：
  > 上面 ② 自己就写了键盘路径存在（`onRowKeydown` → `setActiveRule`，行上 `tabindex=0`
  > 按 ↑↓ 切活动行），是初版规格写完后才加的。所以删列的前提是键盘路径仍在承重，
  > 现由 `frontend/scripts/capture-targets.test.mts` 的「活动行的键盘路径仍在承重」
  > 一组钉住（删掉 `onRowKeydown` 里的 `setActiveRule(next)` 必红）。
  > 本段批注保留，记录这条追认**已被反转**，不应被后人当成仍是设计意图。
- 「＋ 新增变量」创建的新行**自动成为活动行**。
- 填完**不自动跳下一行**（自动跳对只改一行的人是意外；连续填充用 ↑↓ 或点行更快）。

> 明确否决的替代方案：
> - **点值后弹变量选择器**：填 5 个变量要点 10 次，且浮层把刚点的值遮住。
> - **HTML5 dragstart 拖到行**：一旦触发就**取消文本选区**，「拖选子串」直接做不到。
>   > 审计补充：结论（不做 drag-to-row）保留，但**不应表述成平台限制** ——
>   > 还有第三条路：不用 HTML5 drag，改 `pointerdown/move/up` +
>   > `document.elementFromPoint` + 手工构造 `Range`，应用不启动原生拖拽就不会取消选区，
>   > 可用「横向移动=选择、纵向移动=拖到行」区分意图。**本次不做**（复杂度不值），
>   > 但规格不得把它写成"浏览器不允许"。

**无障碍（承重交互必须有键盘路径）**：

「点任意位置切换活动行」是纯鼠标交互，零键盘路径。活动行是**回填归属**的承重概念，
必须有：变量行加 `tabindex="0"` + `role="row"` + `aria-selected`，
上下方向键切换活动行，焦点可见（`:focus-visible` 描边）。
（仓库已有 a11y 意识：`JsonTreeView.vue:28-30` 给 caret 设了 `aria-expanded`/`aria-label`。）

> 2026-09-30 补记：正因为这条键盘路径**已落地并承重**，§4.3 里那个「活动行选择器」
> 列才可以整列移除 —— 它当初是当「键盘用户唯一的显式入口」被追认保留的，而键盘路径
> （行上 ↑↓，`onRowKeydown` → `setActiveRule`）后来才加。反过来：**键盘路径哪天被
> 删掉，这列不能简单加回来就当没发生过** —— 变量表会先失去键盘可达性。

### 4.4 新增变量（每行就地测试）

- 行布局：`变量名 | 路径 | 正则(条件显示) | 测试 | 删除`
  （2026-09-30 起无「活动行选择器」列 —— 活动行由行本身的选中态表示）。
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
- **存量规则的 `regex` 往返不得丢失（数据丢失风险）**：
  `BankOpDialog.vue:256-260` 的 `fillForm` 是**逐字段手抄**
  （`{ var, path, scope }`），`onSaveOp:272-291` 同理。加 `regex` 而不改这两处 →
  编辑任一已有操作再保存，**所有正则规则全部静默消失**。
  - 改成 `Pick`/展开式映射；`OpForm` 类型（`:231`）加字段。
  - 回归断言：`fillForm(createOperation({..., capture_rules:[{var,path,regex}]}))`
    往返后 `regex` 不丢。
- **删除底部那个全局 tester 卡片**（原 `DataBankDrawer.vue:201-217`，现位于
  `BankOpDialog.vue`），
  以及「样例 JSON」textarea、「用上次试运行结果填充」按钮——样例自动来自试运行。

### 4.5 SQL 格式化

- 头栏 **✎** 图标。
- 实现：`keyword 大写 + 缩进对齐`。**不引 SQL parser**（YAGNI，且引了也不准）。
  - 关键字表：`utils/sqlFormat.ts` **自带**（后端没有这张表，见 §4.8 的断言更正）。
  - **必须剥掉字符串字面量与注释再改**，否则 `"it's a select"` 会被改成 `"it's a SELECT"`。
    优先用 Monaco tokenizer（`getLineTokens()`）判定；无 Monaco 的降级路径退化为
    「跳过含引号的行」。
  - 「失败不动内容」改为**可达判据**：**括号或引号未闭合**时才不动内容（结构可判定），
    只在框内红条报错。初版说「纯正则大写几乎永不失败，那条保证是空的」——属实，已修。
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

**清空**：语义**分开命名**，不让一个「清空」背多种含义：

| 按钮 | 清掉 | 保留 | 可恢复 |
|---|---|---|---|
| 清空对话 | 当前会话消息（`DELETE /ai/conversations/{id}`，后端已有） | SQL、变量 | 否 |
| ~~清空试运行~~ | ~~预览区回到未试运行空态~~ | ~~SQL、变量、AI 对话~~ | **已移除，见下** |
| 重置表单 | SQL + 变量 + 预览 + 关面板 | 库里已保存的操作（**二次确认**） | 否 |

> **「清空试运行」已按用户 2026-09-29 决定移除**（保留删除线与原名，未静默删行 ——
> 删掉名字的话，后人就查不到 git 历史里那个按钮叫什么）。理由与替代路径：
>
> - **理由**：它的唯一价值是「只清预览区、保留 SQL 与变量」——但这个诉求本身
>   不成立。清预览区却有结果比没有结果更**误导**（看着像最新的，实际可能是旧的）；
>   而它的代价是每个 Code 卡头栏都多一个元素，和 ▶ 并排却语义相邻，容易被当成
>   「重置这一步」而不是「擦掉结果」。用户裁决：**不留手动入口**。
> - **替代路径（两个都还在）**：
>   1. **「重置表单」**（页脚）——连同预览区一起清，代价是 SQL 与变量也没了，有二次确认。
>   2. **再点一次 ▶**——直接重跑并覆盖上一次结果，刷新预览区且不动任何输入。
> - **实现说明**：`clearRun()` 内部路径（取消参数采集、写操作行数确认、试运行失败、
>   重置表单、打开弹窗、切换 op_type）**全部保留**，只去掉了头栏那一个手动入口；
>   `sampleSeq` 自增作废旧测试结论的逻辑不受影响。

**回填 / 回填并试运行**：

- `回填`：AI 的 SQL 写进上方编辑器 → 若已有非空 SQL **先弹覆盖确认** → 关闭面板。
- `回填并试运行`：回填 + 自动调 preview 接口 + 面板关闭（成功/失败都弹一次结果提示）。
- 两者都**同时回填 AI 的 `capture_suggestions`** 到变量表（变量名冲突时跳过并提示，
  不静默覆盖）。
- 面板关闭**不影响**已写入的 SQL 与变量。

**继续编辑**：输入框 `⌘/Ctrl + Enter` 发送；透传 `conversation_id` 续用上下文。

### 4.7 HTTP 侧的口径裁决（初版存在自相矛盾，必须裁决）

初版同时依赖了两条**互斥**的前提：

- 目标 7 要求「db 与 http 口径完全一致」
- 但继承的 2026-09-27 规格明确规定「http **只显示 body** + 状态摘要」
  （`plans/2026-09-27-preview-unify.md:936`），现状代码正是如此：
  `DataBankDrawer.vue:89` / `BankOpDialog.vue` 传 `runResultView.body`，
  而 `stepTestFormat.ts:102-108` 的 `isHttp` 分支 `rawBody = result.body`（**只有 body**）

**致命后果**（审计实测）：

```
stepTestFormat.ts:111  detectBodyKind 对非 {/[ 开头 → 返回 'text'
JsonTreeView.vue:84    format==='text' → jsonValue = undefined
JsonTreeView.vue:177   → xmlNodes = null → treeKind = 'text'
JsonTreeView.vue:47-53 → 走 v-html 行号分支
```

http 返回纯文本正文时，**整棵树不存在，一个带 `data-jpath` 的叶子都没有，
点值和拖选都无从谈起**。而 `text/plain`、form-urlencoded、纯 JWT 串这类响应非常常见 ——
这正是「拖选子串抠一段」最有价值的场景。

**裁决：选 A 案**（保持 body-only 口径不变，改动小、与既有规格一致）：

- http 预览区沿用 `stepTestFormat` 的 body-only 口径（**不改口径 = 不改手册 §7.10**）
- 为**非 JSON body** 单独设计拾取：
  - body 是合法 JSON/XML → 走树，拾取同 db 侧
  - body 是纯文本 → 按**行**切成虚拟叶子，每行 `data-jpath` = `$.body`，
    单击 = 取整行；**拖选跨行不生成正则**（语义不明），
    只有单行内拖选才走 §4.2.1 的推导
  - body 根是标量（`"abc"` / `123`）→ 单个叶子 `data-jpath` = `$.body`
- 拾取不可用时（body 空 / 退化原文展示）→ **明确禁用 hover 提示**，
  显示「此响应不是 JSON，无法按值回填；可在变量行手写正则」

**顺带**：`stepTestFormat.ts:113,121` 对 body 有 **200KB 前端截断**，发生在
JsonTreeView 之前；而后端 capture 用的是 1MB 值。用户在**被截断**的值上拖选，
note 条里的 prefix 是按截断后文本算的，会与实际捕获值不符。
→ 拾取时若 `truncated` 为真，note 条必须显示
「已截断，推导的正则仅对前 200KB 有效」；或直接在该状态下**禁用拖选**（更保守，选此项）。

### 4.8 SQL 高亮与格式化的依赖真相（初版的两条错误断言）

| 初版断言 | 实测 | 修正 |
|---|---|---|
| 「关键字表复用后端 `step_runner.py:349-366`」 | 那是 `bind_sql_params` 的替换代码。真正的关键字在 `:389-406` / `:879` / `:892` / `:895`，形态是**拒绝词正则 + 动词头白名单**，**不是完整关键字表**。仓库里不存在这张表 | `utils/sqlFormat.ts` 内置自己的关键字表常量 |
| 「Monaco 内置 `sql` 语言已在依赖里」 | `TemplateEditor.vue:36-39` 注释明写「所有 language contrib 挂在主入口，`editor.api` 只是 namespace 本身」，`:513` 只 import `editor.api`；`:95-99` 注册的是**自定义 Monarch（模板 DSL）**。内置 `sql` tokenizer 在 `basic-languages/sql/sql.contribution`，当前 import 策略**拿不到** | 需动态 import `monaco-editor/esm/vs/basic-languages/sql/sql.contribution`，或自写 Monarch |

**格式化的一条硬约束**（初版遗漏）：「关键字大写」必须**剥掉字符串字面量与注释**再改，
否则 `"it's a select"` 会被改成 `"it's a SELECT"`。后端有现成词法器 `_lex_sql`
（`step_runner.py:374` 在用），**前端没有**。

**推荐做法**：用 Monaco tokenizer 判定 —— `editor.getModel().getLineTokens()`
直接告诉你哪些 token 是 keyword，顺带解决 SQL 高亮。剥不掉的（无 Monaco 降级路径）
退化为「只对整行做关键字替换，且跳过含引号的行」。

**「失败不动内容」改成可达判据**：初版说「纯正则大写几乎永不失败，这条保证是空的」。
改为：**括号或引号未闭合**时才不动内容（结构可判定），其余情况都格式化。



## 5. 后端改动

### 5.1 新增草稿预览接口

```
POST /api/v1/projects/{project_id}/bank-operations/preview
```

请求体 = **新的 `OperationPreviewRequest`**（**不复用 `OperationCreate`**），
响应 = 现有 `OperationRunResult`（`{op_type, result, capture}`），写操作计数态另加
`{need_confirm, affected_rows, count_unavailable, confirm_token}`。

#### 5.1.1 为什么必须独立 schema（不能用 `OperationCreate`）

`OperationCreate.name` 是 `Field(..., min_length=1)`（`schemas/bank.py:103`）**必填**。
草稿试运行时用户很可能还没起名字 → 直接 422 + 框架文案，
撞上 §8「不出现英文/框架文案」的硬性条款。

新增 `schemas/bank.py::OperationPreviewRequest`，从新的 `OperationFields` 基类继承
（含 `op_type` / `datasource_id` / `sql_text` / `http_*` / `timeout_ms` / `max_rows` /
`is_write` / `capture_rules`，**不含 `name`**），另加 `confirm_write: bool = False`、
`confirm_token: str | None = None`、`request_ctx`。

#### 5.1.2 守卫次序（**与 `run_operation` 逐项一致，顺序不可调**）

实测 `run_operation`（`bank.py:543-561`）的真实次序：

```
1. 权限         ProjectDep（require_member）
2. 取操作/源归属 _get_project_operation → 404；op.datasource_id is None → 400
3. 取源         _get_project_datasource → 404
4. 授权         check_datasource_access → 403        ← 授权在这里
5. resolve_datasource
6. 写守卫       is_write 且 preset_id 非空 → 400
7. 占位检查     _require_binds → 400                ← 必须在授权与写守卫之后
8. 执行         execute_operation
9. 捕获         capture_values
```

**第 7 步的位置是承重的**：`bank.py:507-510` docstring 明文写着
「未授权调用方不该从错误文案里读出『这条 SQL 缺哪个占位』（信息泄露）」。
把授权排到占位之后会**重新打开这条泄露** —— 这是初版的实质错误，已修。

**不调 `_validate_operation_payload`**：`run_operation` 从不显式调它（闸门在执行层
`run_db_query:1146` / `run_db_write:1180` 里跑）。初版凭空加了一步，会让 preview
比 run_operation 更严，同时让「逐项一致」彻底不成立。前端的「请先选择数据源」等
提示是**唯一**文案来源，服务端不重复校验（见 §8）。

**测试钉住次序**：

- `test_preview_unauthorized_gets_403_not_placeholder_400`（**信息泄露回归**）
- `test_preview_preset_write_400_before_bind_check`
- `test_preview_no_db_write_on_validation_error`
- `test_preview_http_skips_bind_check`
- `test_preview_authorization_precedes_write_guard`

#### 5.1.3 草稿字段装配（初版字段清单缺 3 个，会 500）

`execute_operation`（`step_runner.py:2079-2113`）与 `_http_request_sync` 实际读取：

| 属性 | 读取位置 | 初版是否列 |
|---|---|---|
| `op_type` | `:2097` `:2111` `:2113` | **✗ 缺（第一个被读的字段）** |
| `name` | `:2100`（ds 为 None 的报错文案） | **✗ 缺** |
| `id` | `:1897` `:1907`（HTTP 失败的 logger 实参） | **✗ 缺** |
| `timeout_ms` | `:2094` | ✓ |
| `is_write` | `:2102` | ✓ |
| `sql_text` | `:2106` `:2109` | ✓ |
| `max_rows` | `:2109` | ✓ |
| `http_url` / `http_method` / `http_headers` / `http_body` | `:1848/1864/1865/1888` | ✓ |

`logger` 的实参在调用前**立即求值**，所以「域名解析失败 / 连接超时 / 连接被拒」这类
**极常见**错误都会 `AttributeError` → 500 逃逸，直接违反 §4.1「错误留在框内红条」。

**修法（从根上消灭漂移）**：抽一个共享函数

```python
def run_operation_fields(
    op_type, datasource_id, sql_text, http_method, http_url,
    http_headers, http_body, timeout_ms, max_rows, is_write, op_name,
) -> SimpleNamespace:
    """装配 execute_operation 需要的全部 op 字段。preview 与 run 共用，
    少一个属性就是 500 —— 字段清单只在这里定义一次。"""
```

`name` 传 `op_name or "草稿操作"`，`id` 传 `0`（草稿无 id，仅 logger 用）。

**不构造 ORM 实例、不入 session**：`SimpleNamespace` 只承载属性，喂给
`execute_operation`（它只读 `op.xxx`，不碰 session），杜绝 `session.add` 意外落库。
测试 `test_preview_does_not_persist_operation` 断言连续预览 10 次后
`list_operations` 数量不变。

#### 5.1.4 权限裁决（初版照抄 `run_operation`，但前提已变）

`run_operation` 的权限模型建立在「只能跑别人已审核过的操作」这个前提上。
**preview 打破了这个前提** —— 跑的是**调用方自拟的 SQL**。

现状链路：`ProjectDep = require_member`（`bank.py:62`）+ `deps.py:167-168`
`if project.is_public: return project` → **任意登录用户**对公开项目放行；
`check_datasource_access` 对 `preset_id is None`（自建源）**直接 return**
（`step_runner.py:2039-2041`）→ **自建源无任何按人授权**。

结果：访客原本只能跑项目已发布的操作，改动后可以**自己拼任意 SELECT**，
打到项目里任意自建数据源。`validate_readonly_sql` 只拦「非 SELECT / DDL / OUTFILE /
多语句」，**不拦 `SELECT password FROM users`**。

**裁决：preview 端点改用 `ProjectWriteDep`（`require_member_strict`）**。
理由：preview 是**执行**不是查看，且执行的是调用方自拟的语句。
原 `run_operation` 保持 `ProjectDep` 不变（它跑的是已审核操作，前提成立）。

**越权矩阵测试**（缺一不可）：

- 未授权 / viewer / 公开项目访客 × {preview 读, preview 写, confirm_write} → 全部 403
- 成员 × preview 读自建源 → 200
- 公开项目访客 × `run_operation`（存量行为）→ 仍可跑已发布操作（防回归）

### 5.2 capture_rules 扩可选 regex

`CaptureRule`（`schemas/bank.py:15-18`）加**可选**字段：

```python
regex: str | None = Field(None, max_length=500, description="可选：对 path 取到的字符串再跑一次正则，取第 1 个捕获组；无捕获组取整个匹配")
```

`capture_values`（`step_runner.py:1031-1072`）的求值顺序：

```
1. 现有 JSONPath 分支（path 非空）→ values
2. regex 非空：
     - values 必须全部是 str，否则 400「正则只能作用于字符串」
     - 对每个 str 跑 re.search(regex)；无捕获组取 group(0)，有则取 group(1)
     - 命中 0 → None（与现有"未命中"口径一致）
3. 仍无 regex → 现有 0/1/多 命中逻辑一字不动
```

- **regex 非法** → `BAD_REQUEST` 点名是哪个变量（与现有 path 非法的处理同款），
  `re.error` 的 str 常内嵌用户原串片段，**截断到 80 字符**。
- **存量零影响**：`regex` 不填 = 行为逐字不变。`capture_rules` 存量数据无此字段，
  pydantic 默认 `None`。

#### 5.2.1 ReDoS 防护（初版的 `len <= 100_000` 是假防护，已废弃）

**实测证据**：`re.search(r"(a+)+$", "a"*n + "!")`（尾部 `!` 强制失配 = 最坏回溯）：

| n | 耗时 |
|---|---|
| 100 | > 20 s 未完成 |
| 500 | > 20 s 未完成 |
| 2000 | > 20 s 未完成 |
| 100000（初版设的上限） | > 120 s 被 harness 掐断 |

**101 个字符就足以挂死一个 worker 线程。** 初版设的 100KB 上限比危险阈值大三个数量级，
等于没有防护。

**风险是持久的，不是只在试运行**：`re.search` 在事件循环里**同步**执行
（`bank.py:564` 试运行、`step_runner.py:2222` **mock 渲染时的前后置步骤**）。
用户可编辑的 `regex` 会存进 `capture_rules` JSON 列，然后在这两条路径上跑 ——
一次 ReDoS 规则 = **持久化 DoS，重启才解**。

**处置（三层，缺一不可）**：

1. **换引擎（首选）**：用 `re2`（线性时间，天然免疫 ReDoS）。
   **实施时已确认：本项目环境装不上**（`import re2` → ModuleNotFoundError，已实测），
   所以**第 2 条是唯一的第一道防线，不是可选优化**。
2. **静态体检（必做）**：用 `re._parser` 解析 AST（CPython 无公开 AST API，
   这是私有模块，3.11+ 从 `sre_*` 改名到 `re._*`，语义没变；取不到时回落文本判据）。
   拒绝**量词子树里再含量词**的形态——这一条同时覆盖：

   | 形态 | 初版是否漏 | 长度 | 实测耗时 |
   |---|---|---|---|
   | `(a+)+$` | 已拒 | 6 | >20s（101 字符即可挂死） |
   | `(a{1,10})+$` | **初版漏** | 11 | 4.247s（26 字符值） |
   | `(a{0,100})+$` | **初版漏** | 12 | >8s（31 字符值） |

   根因：文本判据 `\([^()]*[+*][^()]*\)\s*[+*]` 的 `[^()]*` 匹配不到 `{0,100}`
   里的「量词语义」（它只是个字符序列）。**只有解析树知道 `{0,100}` 是 MAX_REPEAT 节点。**
   另加两条：顶层重叠交替分支（`(a|a)+`）、`{n,m}` 的 `n > 1000`。

   拒绝文案：`正则有嵌套量词，可能导致长时间卡顿，请简化`
3. **有界嵌套的例外**：全部量词都有显式上界、且重复次数**乘积 ≤ 4096** 时放行。
   4 KB 不是随便取的：`^(?:\d{1,3}\.){3}\d{1,3}$`（抠 IP 段）的乘积是 27，
   留两个数量级余量。无条件拒绝有界嵌套等于把「从字段值里抠出一段」这个
   核心场景砍掉一半。`(a{1,1000}){1,1000}` 乘积 10^6 仍被拒。
4. **长度上限（仅作为兜底）**：**8 KB**，超限 `…的值超过 8000 字符，不支持正则捕获`。
   **报字符数不报 KB**：8000 整除 1024 得 7，说「7KB」会让用户以为阈值是 7168。

**为什么不能只靠长度上限**：8KB 仍是危险阈值的 80 倍。
**为什么不能只靠引擎切换**：`re2` 装不上（实测）；且 `re2` 不支持反向引用与部分
高级语法，用户的正则可能写不出来，必须有静态体检给出可操作的中文提示。

**测试纪律**：**禁止**在 pytest 里直接 `re.search` 一个 `(a+)+$` 配长字符串
（会把测试进程挂死）。静态体检的用例如**只测"是否被拒绝"**（拒绝发生在跑之前）。
补规则时同样不许实际执行危险形态。

### 5.3 AIConversation 加 op_id

```python
op_id = Column(Integer, ForeignKey("mockplat_bank_operations.id", ondelete="CASCADE"),
               nullable=True, index=True)
```

- 可空 + 索引；`downgrade` 直接 drop。
  **锁表措辞更正**：可空列 ADD COLUMN 在 MySQL 8.0.12+ 走 ALGORITHM=INSTANT（近乎无锁），
  但同一条 `ADD INDEX` 是 INPLACE，**会拿短暂的元数据排他锁**。本表行数极小，
  运维可接受，但不得笼统说成「不锁表」。
- `SqlAssistRequest` 加**可选** `op_id`；`sql_assist` 落库时写入。
- `list_ai_conversations` 加**可选** `op_id` 查询参数：给了就过滤，不给保持现状
  （前端历史列传 op_id，其它调用方零影响）。**必须与 `kind='sql'` 一起传**
  （`ai_assist.py:747` 的 kind 分支），否则历史列会把 template 会话也列进来。
- **新建操作的 op_id 为空**：首次点 ✦ 时前端把当前 `opForm.id`（可能是 undefined）
  传上去；保存操作成功后，若本地记着待绑定的 conversation_id，发一次
  `PATCH /ai/conversations/{id}` 绑定。**该接口不存在，需新增**。
- **表结构三处同步**（AGENTS.md 强制）：`models/ai_conversation.py`、
  `alembic/versions/NNNN_*.py`（upgrade/downgrade 可逆，临时库试跑）、
  `mockapi_schema.sql`。

#### 5.3.1 绑定接口的权限（初版只写了半句「同项目内绑定」，不够）

既有同族端点的防 IDOR 口径是「项目级路径 + `project_id` 过滤」——
`ai_assist.py:773-782`（messages，注释明写「防止任何登录用户跨项目读取他人会话内容（**IDOR**）」）、
`:813+`（delete，「防跨项目越权删除」）。

绑定要写**两个**归属，缺一不可：

```python
# 1) 会话属于本项目，否则跨项目改别人会话
conv = select(AIConversation).where(id == cid, project_id == project.id) → None 则 404
# 2) op_id 属于本项目，否则可以把会话挂到别的项目的操作上
#    （AIConversation 与 BankOperation 之间**没有 ORM relationship**，纯 FK 不会自动挡）
op = select(BankOperation).where(id == op_id, project_id == project.id) → None 则 404
```

测试：`test_bind_conversation_rejects_cross_project_op`、
`test_bind_conversation_rejects_cross_project_conversation`。

**并发绑定**：两个用户各把自己的会话绑到同一条操作上，胜者随机（后写覆盖）。
至少在规格里写明「后写覆盖」这一语义；若要更强保证需加乐观锁（本次不做，记为已知限制）。

### 5.4 扩展 bank-jsonpath-test

现有 `test_jsonpath`（`bank.py:329`）加**可选** `regex` 字段。
**不加 `matched: bool`**（初版的冗余）：正则非法已走 400 抛异常，客户端按 HTTP status
就能区分；且 `matched` 与 `jsonpath_ng` 的 `Match` 概念同名，易混。命中数用现有
`values: list` 的长度表达即可。

## 6. 前端改动

### 6.1 改动文件

| 文件 | 改动 |
|---|---|
| `components/workbench/BankOpDialog.vue` | **已存在**（另一会话抽出）→ 本次改造：Code 卡 / 变量表 / AI 面板 |
| `components/common/PickableBodyBox.vue` | **新增**（薄壳：BodyPreviewBox + 拾取/拖选） |
| `components/common/JsonTreeView.vue` | **加** `pickable` prop（默认 false）+ `data-jpath` + 两个事件；**`FlatLine` 加 `path`/`isArr`**（§4.2.0）；默认路径**行为**一字不改 |
| `components/common/BodyPreviewBox.vue` | **加 `pickable` 透传**（初版漏了 —— 薄壳打不开拾取，见 §4.2.0） |
| `components/workbench/bankWriteGuard.ts` | 红框模板串抽成共享函数；preview 与它共用（§7.7） |
| `frontend/scripts/pick-rule.*.test.mts` | **新增**：`toJsonPath` 转义 + `renderedToSourceOffsets` 偏移映射断言 |
| `frontend/scripts/sql-format.*.test.mts` | **新增**：关键字大写 + 字面量/注释不误伤 |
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

- `FlatLine` 加 `path: string` + `isArr: boolean`（§4.2.0），
  `walkJson` 构造每一行时写入（`isArr` 现成于 `:334`）。
- 叶子行（`primitiveVNode` / 文本行）的 span 加 `data-jpath`，值由
  `utils/pickRule.ts::toJsonPath(path, isArr)` 生成。
  注意 `content` 是**函数式 vnode**（`:293` `content: () => VNode`），
  属性只能在 `h()` 里手动加；`primitiveVNode` 需多收 `path` 参数
  （它现在只收 `v`，`:296`）。
- 容器级 `mouseup`：**用 `:onMouseup="pickable ? onUp : undefined"` 条件绑定**。
  初版写「非 pickable 时不注册监听」——机制描述有误：模板里的 `@mouseup` 是内联
  表达式，DOM 上**恒有监听**，只有 handler 首行短路才能做到行为隔离。
  用条件绑定才是真的不挂。
- handler 内**排除** `.jt-caret`（折叠箭头，`:31` 有 `@click`）与
  `.jt-summary`（行内摘要，`:367` 有 `onClick` 切换折叠）—— 浏览器点 button
  通常会折叠选区，否则误触发。
- emit `pick({ path, value })` 与 `pick-range({ path, selected, value })`。
- **回归面真相**：`JsonTreeView` **仅由 `BodyPreviewBox` 单点引入**
  （`BodyPreviewBox.vue:17`），9 个组件消费 `BodyPreviewBox`。
  初版说的「14+ 处」是把 BodyPreviewBox 的 14 处落点与 JsonTreeView 混为一谈。
  真实面更小，opt-in 的论证更有力。

## 7. 安全与性能

1. **XSS**：预览文本全部经 `JsonTreeView`（树分支 vnode 渲染，text 分支先 escapeHtml）。
   本次**不新增任何 `v-html`**。`data-jpath` 是属性绑定，值来自内部路径计算，
   非用户输入，但仍走 Vue 属性转义。
2. **正则 ReDoS**：**三层处置**（§5.2.1）—— 优先换 `re2` 引擎 + **必做**静态体检
   （拒绝嵌套量词等）+ 8KB 长度兜底。**初版的 `len <= 100_000` 是假防护，已废弃**
   （实测 101 字符即挂死 > 20s）。
   该正则会持久化进 `capture_rules` 并在**真实 mock 渲染路径**（`step_runner.py:2222`）
   上运行，是**持久化 DoS**，不是一次性试运行风险。
3. **SSRF**：HTTP 侧走 `run_http_request` 既有逻辑（钉 IP + 私网拒绝），
   预览接口**不得**另写 httpx 调用。预览接口与 `run_operation` 同一函数。
4. **草稿不落库**：预览接口不 `session.add`。测试
   `test_preview_does_not_persist_operation` 断言预览后 `list_operations` 数量不变。
5. **草稿写操作的红框 —— 必须是「凭票执行」不是「先问后做」**：

   `is_write=true` 的草稿没有 op_id，`bank-op-count`（`bank.py:583`）收的是 `op_id`，
   **无法直接用于草稿**。

   **初版设计的缺陷**：「返回计数 → 弹框 → 重发同一请求带 `confirm_write: true`」
   在没有**不可篡改的确认凭证**时存在 TOCTOU 窗口 —— 用户在红框上看到「将影响 3 行」，
   点确认前的 100ms 里 SQL 草稿被改掉（或另一个成员改了这条操作），
   实际执行的是另一条语句。**红框的全部价值是「你确认的那个数字，就是会执行的那个数字」**，
   没有 token 绑定，这个价值归零。

   ```
   第一次请求（confirm_write 缺省/false）：
     → 复用 derive_count_sql 计数，返回
       { need_confirm: true, affected_rows: N, count_unavailable: false,
         confirm_token: <服务端签发，绑定 sql_digest + 过期时间> }
     → 不执行任何写语句

   弹窗弹红框（文案沿用 bankWriteGuard）

   第二次请求（confirm_write=true，必须带 confirm_token）：
     → token 过期 → 400「确认已失效，请重新试运行」
     → sql_digest != 当前草稿 SQL 的 digest → 409「SQL 已变更，请重新试运行」
     → 通过才 execute_operation（真执行）
   ```

   - `count_unavailable` 分支：`derive_count_sql` 对 **INSERT 直接 400**
     （`step_runner.py:1002-1004`）、对多表 UPDATE 400（`:1005-1006`）。
     此时**不失败整个 preview**，返回 `{need_confirm: true, affected_rows: null,
     count_unavailable: true}`，红框文案沿用现有的
     「未知（该语句不支持行数预览，如 INSERT）」（`bankWriteGuard.ts:258,270`）。
     否则草稿 INSERT **永远试运行不了** —— 功能回退。
   - ~~保住 `bankWriteGuard.ts:268` 的「1 行 + 有 WHERE 免确认」体验：
     `affected_rows <= 1 且含 WHERE` 时**不需要 confirm_token**，直接执行。~~
     **已被实现推翻（2026-09-29 任务 12 终审，显式决定，不是实现时漏掉）**：
     改为**一律确认** —— 写操作的 `need_confirm` 恒 `true`，
     `affected_rows` 只用来拼红框文案。
     - **理由**：这条免确认口子与票据的 TOCTOU 保证**直接冲突**。票据绑的是
       「计数那一刻的 SQL + 上下文」，用户看着「1 行」点下去，中间那段时间里
       匹配行可以变成 3 行；免确认等于把「刚才数到 1 行」当成「只会写 1 行」的
       事实，**而那恰恰是票据机制存在的全部理由**。
     - **方向是安全的**：多一次确认，不是少一次。代价只是 1 行的 UPDATE 也点一下。
     - **与手册现状一致**（`user-manual.md` 7.9「无 WHERE 或预估影响超 1 行时弹
       红色确认框」+ 7.10「草稿写操作是两跳」）——**以实现为准，手册不动**。
       已保存操作仍走 `bankWriteGuard.ts` 的既有体验，本次未改。
   - **防重提交**：写操作要两次点击，「快速点两下 ▶」= 两次 `confirm_write: true`
     = **两次写入**。必须 `:loading` + 请求序号丢弃 + 同一 `confirm_token`
     **一次性消费**（用过即作废，重复提交 → 409）。
   - `bankWriteGuard.ts` 列入 §11：红框模板串抽成共享函数，
     否则「与 bank-op-count 同一句文案」必然漂移（该文件 docstring 开头专门警告过）。

   测试：`test_preview_write_requires_confirm`（未确认时零写入）、
   `test_confirm_token_single_use`、`test_confirm_token_rejects_changed_sql`。
6. **性能**：`JsonTreeView` 的 1MB/5000 节点/100 层/5000 行上限**全部沿用**。
   拖选监听是**单个容器级** `mouseup`（非每节点），O(选区)。
   正则推导是纯字符串操作，无回环。
   - **大结果集**：`max_rows` 上限 1000（`schemas/bank.py:113`），1000 行 × N 列很容易
     撞 `JsonTreeView` 的 `MAX_NODES = 5000`（`:200`）→ 全部自动收起 →
     **点值回填变得不可用**。规格必须处理：命中 `overCap` 时提示
     「结果过大已自动收起，请用变量行的测试按钮逐个确认」并禁用 hover 拾取。
7. **迁移可逆**：alembic 迁移临时库试跑 upgrade→downgrade→upgrade 三轮。
   - 措辞更正：可空列 ADD COLUMN 在 MySQL 8.0.12+ 走 INSTANT（近乎无锁），
     但同一条 `ADD INDEX` 是 INPLACE，**会拿短暂的元数据排他锁**。
     本表行数极小，运维可接受，但不得笼统说成「不锁表」。
8. **级联删除：必须应用层做，不能指望数据库**（初版此处判断错误，已由任务 4 审查推翻）：

    初版写「`ondelete="CASCADE"` + `session.delete(op)` → 删操作会连带删会话」。
    **这只在有 FK 的库里成立**，而生产库不是那种：
    - `mockapi_schema.sql` 第 4 行明文规定「为兼容无 REFERENCES 权限的共享库账号，
      本脚本**不创建外键约束**；级联清理由应用层保证（见 `app/services/cascade.py`）」
      —— 全文件零 `FOREIGN KEY`
    - 而 `cascade.py`（写下这条时）**根本没有 `AIConversation` 相关代码**
    - `delete_operation` 当时只有 `session.delete(op)`，没有任何连带删

    → 真实行为是**残留孤儿会话**，不是级联。而 `list_ai_conversations` 不 JOIN 过滤，
    孤儿会话会**永远出现在历史列表里且清不掉**（用户删掉操作后 AI 历史无声堆积）。

    **已修**：`delete_operation` 在 `session.delete(op)` 之前先
    `delete(AIConversation).where(op_id == op.id, project_id == project.id)`，
    同事务提交。`op_id IS NULL` 的会话不受影响（SQL 里 `NULL == x` 为 UNKNOWN）。
    迁移侧另在 `0040` 建了真 FK（`fk_ai_conversations_op_id`，`ON DELETE CASCADE`），
    两层并存互不冲突：DB CASCADE 在无 FK 的库里不触发，应用层删除在有 FK 的库里
    删不存在的行也不报错。

    产品后果（**不可恢复，需同步进手册 §7.10**）：删一条操作会连带删掉它的 AI 会话历史。

## 8. 错误文案（vendor-neutral，逐条钉住）

| 场景 | 文案 | 禁止 |
|---|---|---|
| 草稿缺数据源 | `请先选择数据源`（**仅前端**，见下注） | 不出现内部字段名 |
| 草稿缺 SQL | `请先填写 SQL`（**仅前端**） | — |
| SQL 闸门拒绝 | 沿用 `validate_readonly_sql` 原文 | 不改写、不吞掉 |
| 占位未绑 | 沿用 `_require_binds` 原文（点名缺哪个） | 不简化成「参数错误」 |
| 写操作红框 | 沿用 `derive_count_sql` / `bank-op-count` 原文 | — |
| 草稿写操作待确认 | `将影响 {N} 行，确认执行？` | 不显示「已执行」 |
| 正则非法 | `变量 {var} 的正则非法：{regex}（{err}）` | 不抛 500 |
| 正则作用非字符串 | `变量 {var} 取到的是 {类型}，正则只能作用于字符串` | `{类型}` **必须中文化**：数字/布尔/对象/数组/null。**不许输出 `int`/`dict`/`list`/`str`**（否则违反本节自己的硬性条款） |
| 正则值过长 | `变量 {var} 的值超过 8KB，不支持正则捕获` | — |
| 正则有嵌套量词 | `变量 {var} 的正则有嵌套量词，可能导致长时间卡顿，请简化` | 不抛 `re2`/`re` 的英文异常 |
| 无试运行结果就点测试 | `请先点试运行，拿到结果后再测试变量` | — |
| 回填覆盖已有 SQL | `当前 SQL 非空，回填会覆盖它。继续？` | — |
| 变量名冲突 | `变量 {name} 已存在，已跳过` | 不静默覆盖 |
| AI 未启用 | 沿用现有「AI 助手未启用」文案 | — |
| 历史为空 | `这个操作还没有 AI 记录` | 不显示空白框 |

**硬性**：不整页倾倒堆栈、不出现 `500`、不出现英文异常类名。

**重复文案的口径（审计指出）**：前两条与后端 `db_query 操作必须选择数据银行中的数据源`
（`bank.py:256`）/`db_query 操作必须提供 SQL`（`:259`）说法不同。
按 §5.1.2 **不调 `_validate_operation_payload`**（闸门在执行层跑），
所以这两条是**唯一**文案来源 → 必须在实现时确认它们只在**前端**出现，
服务端不再重复校验，否则必然两处漂移。

## 9. 手册同步（AGENTS.md 强制）

`docs/user-manual.md` 数据银行章节：

- 「捕获规则」全部改称「新增变量」，并说明它就是捕获规则（避免老用户找不到）。
- 新增：草稿试运行（不用保存就能跑）、点值回填、拖选子串生成正则、活动行。
- 新增：SQL 格式化。
- 新增：AI 面板的历史/清空/新开窗口/回填。
- **扩写 `### 7.10 预览区（行号 + 折叠）`**（`user-manual.md:781` 已有此节）——
  **不是新增一节**，重复会造成 `test_anchor_aliases_resolve` 失败。
- 新增：删除操作会连带清掉其 AI 会话历史（§7.10 的级联后果）。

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
- 前端类型：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净
- 前端脚本：`cd frontend && npm test`（4 个既有 `.mts`）**+ 新增**
  `pick-rule.*.test.mts` / `sql-format.*.test.mts`。
  `bankWriteGuard.ts:12-35` 的 docstring 已把「改这个文件后必须重跑哪些脚本、
  基线多少条断言」写成承重项 —— 本规格改了它，必须重跑。
- 手册门禁（**初版漏了，本规格改手册就必须跑**）：
  `backend/tests/test_manual_consistency.py`（手册第 7 章示例必须能真实渲染通过）、
  `backend/tests/test_manual_deslop.py`（禁用词 + `test_anchor_aliases_resolve`
  要求 `ManualDrawer.vue` 的 `ANCHOR_ALIASES` 每个目标在手册里有对应 heading slug）
- 浏览器：**5173 端口**（AGENTS.md 硬性：唯一前端入口，禁止 worktree 另起端口）
  逐点验收，`db_query` 与 `http_request` 各走一遍全流程；结论必须写明访问端口

### 10.3 测试工程师测试（≥5 个边界用例）

等价类/边界值，覆盖矩阵之外至少：

1. **脏数据**：HTTP body 返回 `<script>alert(1)</script>` → 预览不执行（XSS）
2. **空值**：SQL 返回 0 行；HTTP 204 无 body → 预览空态、点值无反应不报错
3. **正则边界**：`regex` 空串 / 超长(>500) / **静态体检拒绝 `(a+)+$`（只测"是否被拒绝"，
   绝不实际执行 —— 会挂死 pytest）** / 捕获组不存在 / 多个捕获组取第 1
4. **非字符串**：`$.body.count` 是数字却配了 regex → 明确 400 而非静默跳过
5. **截断**：HTTP body > 1MB → 截断标记 + 正则对截断后的值求值
6. **跨协议串扰**：Content-Type 说 json 但正文是 HTML → 嗅探以内容为准
7. **写操作**：草稿 is_write=true 未过红框 → **拒绝执行**（不是静默只读）
8. **预览不落库**：连续预览 10 次后 `list_operations` 数量不变
9. **JSONPath 特殊键**（`pick-rule.*.test.mts`）：key 含 `.` / 空格 / CJK / 数字开头 /
   数组下标与数字键的区分 / 根标量 → `toJsonPath` 正确 bracket-quoted
10. **偏移映射**（`pick-rule.*.test.mts`）：`renderedToSourceOffsets` 对
    含引号 / 反斜杠 / 真实换行 / CJK 的字符串叶子映射正确
11. **折叠重排**：拖选过程中折叠状态变化 → 不误报
12. **confirm_token**：重复提交 → 409；SQL 改动后 → 409
13. **越权矩阵**：见 §5.1.4
14. **regex 往返**：`fillForm` → `onSaveOp` 后 regex 不丢（I3）

## 11. 实施拆分（审计建议：不要做成一个实现计划）

AGENTS.md 的 DoD 三关（质疑者审计 / 实际验证含 MySQL 迁移三轮 / ≥5 边界用例）
在本范围下**塞不进一个计划**。涉及 17+ 文件、2 个新端点、1 条新模型列 + 迁移、
1 条新执行分支、1 个共享渲染组件的新交互模式、1 次弹窗架构改造、2 个新纯函数、
2 组新测试、1 次手册重写、1 份 schema 同步。

### S1 — 后端地基（无新交互，全部可 pytest 钉死，DoD 最干净）

- `OperationPreviewRequest`（独立 schema，非 `OperationCreate`）
- preview 端点 + 共享字段装配 `run_operation_fields()` + `confirm_write` 计数
  + `confirm_token` 防漂移 + INSERT 的 `count_unavailable` 分支
- 守卫次序（按 §5.1.2 修正）+ 5 条次序测试 + 越权矩阵测试
- `CaptureRule.regex` + `capture_values` 正则分支 + **ReDoS 三层处置（§5.2.1）**
- `test_jsonpath` 扩 regex
- `AIConversation.op_id` + 迁移（upgrade/downgrade/upgrade 三轮，MySQL 临时库）
  + `list_ai_conversations` 的 `op_id` 过滤 + `PATCH` 绑定（双重归属 + IDOR 测试）
- 手册 + `mockapi_schema.sql` 同步

### S2 — 前端调试闭环（依赖 S1）

- `BankOpDialog` 的 Code 卡 + ▶试运行 + 可折叠预览区 + 变量表
  （**先不做拖选**）+ 删 tester + 活动行 + SQL 格式化 + AI 面板四态
  + readonly 决策 + 防重提交 + 键盘可达
- `bankWriteGuard.ts` 红框模板串抽共享

### S3 — 拾取与拖选（风险最高，独立）

- `JsonTreeView.pickable`（`FlatLine` 加 `path`/`isArr`）+ `BodyPreviewBox` 透传
- `utils/pickRule.ts`：**结构化路径 → bracket-quoted JSONPath**（§4.2.0）
  + **渲染↔原值偏移映射**（§4.2.1）+ charClass 推导
- http 纯文本 body 的虚拟叶子方案（§4.7）
- `frontend/scripts/pick-rule.*.test.mts` 断言

**为什么 S3 必须切独立**：它是唯一碰共享渲染组件的部分、唯一没有现成回归网的部分，
且两个核心算法（路径转义、偏移映射）在初版规格里**是错的**。
混进 S1/S2 会把「算法未定」的风险摊到整个计划的验收里。

## 12. 改动文件清单

**新增**：
- `backend/alembic/versions/NNNN_ai_conversation_op_id.py`
- `frontend/src/components/common/PickableBodyBox.vue`
- `frontend/src/utils/pickRule.ts`
- `frontend/src/utils/sqlFormat.ts`
- `frontend/scripts/pick-rule.*.test.mts`、`frontend/scripts/sql-format.*.test.mts`
- `backend/tests/test_bank_preview.py`
- `docs/superpowers/specs/2026-09-29-op-edit-dialog-design.md`（本文件）

**修改**：
- `backend/app/models/ai_conversation.py`
- `backend/app/schemas/bank.py`（新增 `OperationPreviewRequest`、`CaptureRule.regex`）
- `backend/app/schemas/ai.py`（SqlAssistRequest + op_id）
- `backend/app/routers/bank.py`（preview 接口、test_jsonpath 扩 regex）
- `backend/app/routers/ai_assist.py`（op_id 落库、查询参数、绑定接口）
- `backend/app/services/step_runner.py`（capture_values 正则分支 + 长度上限）
- `frontend/src/components/common/JsonTreeView.vue`（`pickable` opt-in + `FlatLine` 加 `path`/`isArr`）
- `frontend/src/components/common/BodyPreviewBox.vue`（`pickable` 透传）
- `frontend/src/utils/bankWriteGuard.ts`（红框模板串抽共享）
- `frontend/src/components/workbench/BankOpDialog.vue`（改造：Code 卡/变量表/AI 面板/删 tester）
- `frontend/src/components/workbench/DataBankDrawer.vue`（仅在需要时同步引用）
- `frontend/src/components/workbench/CodeTemplateCard.vue`（可能微调：SQL 卡复用；
  若现有 padding/圆角与 SQL 卡不冲突则**不改**）
- `backend/tests/test_bank.py`（补 capture regex 回归 + 存量兼容断言）
- `frontend/src/api/bank.ts`、`frontend/src/api/ai*.ts`
- `mockapi_schema.sql`
- `docs/user-manual.md`
