# AI 面板共享壳 —— 设计规格

日期：2026-09-30
状态：**已实施**（2026-09-30）
实现计划：`docs/superpowers/plans/2026-09-30-ai-panel-shell.md`
落地提交：`f08b0a0`（A 侧接线）、`185e14d`（壳加 `#top` 全宽插槽）、`ca23648`（B 侧接线）
取代：无（首次统一）。相关既有规格：`2026-09-30-capture-flexible-design.md`（只填正则，与本规格无关）

---

## 1. 目标与非目标

### 目标

响应模板的 AI 面板与前后置步骤的 AI 弹窗**外观不一致**。用户在两者间来回用，认不出是同一个功能。统一成同一种形态，并且**只维护一份壳**。

### 非目标

- **不改任何 AI 能力**。B 独有的 12 项（思考过程、语法解释、进度轮询、可中止、任务跨刷新恢复、历史三重筛选、补充信息双模、银行变量样例、`ui_lang`、三动作 + 并排 diff、日志「问 AI」槽位）与 A 独有的 5 项（四态、⌘/Ctrl+Enter、页脚统一回填、`op_id` 迟到补绑、捕获建议合并）**一项都不许丢**。
- **不动后端**。两个面板走不同端点（`/ai/sql-assist` 与 `/ai/template-assist`），本次不合并它们。
- **不改 `utils/aiSqlPanel.ts` 的任何导出签名**。它有 128 条断言钉着，壳只复用、不改它。
- **不删任何一方**。两边都继续存在，只是共用壳。

---

## 2. 现状（实测，两份完全独立的实现）

| | A：前后置步骤 | B：响应模板 |
|---|---|---|
| 文件 | `BankOpDialog.vue:567-698`（内嵌） | `AiAssistDrawer.vue`（1872 行） |
| 容器 | `el-dialog` `min(900px,94vw)` `top=6vh` `append-to-body` | `el-drawer` 固定 `560px` |
| 布局 | 左 200px 历史列 + 右会话流 + 页脚动作条 | 单列聊天气泡（左灰/右蓝） |
| 历史 | 左列 `<ul>` 常驻 | header `el-select` 下拉 + 720px 独立 dialog |
| 状态 | 四态 `panelMode`（`new`/`last`/`browse`/`closed`） | 无 |
| 动作位置 | 页脚统一（`latestFillableTurn` 只认最后一轮通过） | 每张卡片内三按钮（每轮各管各的） |
| CSS | `op-ai-*`（scoped，22 条） | `aa-*`（scoped 501 条 + 全局 12 条） |
| 配色 | `--el-*` | `--mp-color-*` |

**共用的只有 2 个零件**：`AiSourceSelect`、`BodyPreviewBox`。会话列表、消息流骨架、状态判定全是各写一份。

### 2.1 为什么 B 从抽屉换到 dialog 是必需的

不只是「为了像 A」。抽屉的 `560px` 装不下 A 的「左 200px 历史列 + 右会话流」——换过去必然要加宽，那侧栏就失去意义了。而且 B 的全局 CSS 里有一条

```css
.el-drawer.ai-assist-drawer .el-drawer__body { display:flex; flex-direction:column; overflow:hidden; min-height:0; padding:0 }
```

它是 `.aa-layout` / `.aa-foot` 贴底 flex 布局的**唯一支撑**（`aa-banner`/`aa-foot` 的 `flex-shrink:0` 依赖它）。改成 dialog 后这条规则必然失效，布局要重建 —— 正好在壳里一次重建干净。

---

## 3. 共享边界：壳 vs 插槽

**只共享壳层。消息内部内容一律留插槽。**

### 3.1 壳拥有的 DOM

从 A 逐字搬过来，**类名一并改名 `op-ai-*` → `aip-*`**（理由见 §5.5），另有两处外部类名换成本壳自己的（见 §5.1）：

```
el-dialog（min(900px,94vw） / top=6vh / append-to-body / :close-on-click-modal=false）
  class="aip-dialog"
└ .aip-body（flex）
  ├ aside.aip-side            「新开窗口」+ #side-actions 插槽 + 提示 + <ul> 会话列表
  └ section.aip-main
    ├ .aip-head               mode tag + 标题 + 「继续编辑」（仅 browse 态）
    ├ 错误条（.aip-err）
    ├ .aip-stream             空态提示（.aip-hint）+ 消息行骨架 + 载入中提示
    └ #composer 插槽
└ #footer 插槽（可空）
```

消息行骨架 = `.aip-msg` + `.aip-msg-role`（我/AI）+ `.aip-msg-body`；**user 侧** `.aip-user-text` 由壳渲染（用户原文没有业务差异），**assistant 侧**整个 `#assistant` 插槽交给父组件。

> 本文后续所有类名一律写**改名后**的 `aip-*`。

### 3.2 壳的契约

**Props** —— 全部是展示态与导航态，**不含任何数据加载**：

| prop | 类型 | 说明 |
|---|---|---|
| `modelValue` | `boolean` | 开关 |
| `title` | `string` | 对话框标题 |
| `mode` | `AiPanelMode` | 四态（复用 `aiSqlPanel` 的类型） |
| `headTitle` | `string` | 顶栏标题 |
| `emptyHint` / `historyHint` / `loadingHint` | `string` | 三处提示文案 |
| `streamError` | `string` | 流上方错误条，空串不渲染 |
| `loading` | `boolean` | 生成在飞（锁左列与「继续编辑」） |
| `convs` | `ConvBriefLike[]` | 左列会话列表 |
| `convsLoading` | `boolean` | 左列载入中 |
| `activeConvId` | `number` | 高亮的会话（0 = 新窗口） |
| `activeTurnCount` | `number` | 左列副标题里的「· N 轮」 |
| `messages` | `ShellMessage[]` | 归一化消息 |

`ShellMessage = { key: string; role: 'user' | 'assistant'; userText?: string }`

**Emits**：`update:modelValue` / `new-conv` / `select-conv(id)` / `resume-conv`

**Slots**：

| 插槽 | 内容 |
|---|---|
| `assistant`（scope: `{ msg, index }`） | 每条 AI 消息的内部内容 |
| `composer` | 底部输入区 |
| `footer` | 页脚动作条，**可空**（B 不接） |
| `side-actions` | 左列顶部额外入口（B 的历史筛选入口） |

会话标题与时间**不传函数 prop** —— `convTitle` / `formatConvTime` / `turnCount` 本就在 `aiSqlPanel.ts` 且与 SQL 无关，壳直接复用。

### 3.3 刻意不搬进壳的

数据加载与消息解析：两边的加载条件不同（A 按 `op_id` 过滤，B 按 `kind='template'`），解析函数不同（`parseSqlTurn` vs `parseAssistant`）。**壳只管「长什么样」，父组件管「是什么」。**

对应 A 侧留在原地的编排函数：`loadAiConvs` / `openAiConv` / `enterAiPanel` / `loadStatusHint` / `openAiSql` / `resetAiPanelState`。

---

## 4. 两边的迁移清单

### 4.1 A（`BankOpDialog.vue`）

| 动作 | 内容 |
|---|---|
| 替换 | `567-698` 的壳标记 → `<ai-panel-shell>` + `#assistant` / `#composer` / `#footer` 三插槽 |
| 搬进 `#assistant` | 「生成的 SQL」「样例数据」「解释」「捕获建议」四块 + 状态 tag + 「应用」按钮 |
| 搬进 `#composer` | 输入 form + 「AI 源」+ 「清空对话」+ ⌘/Ctrl+Enter |
| 搬进 `#footer` | 关闭 / 回填 / 回填并试运行 + `aiBackfillTip` |
| CSS **剪切** | `.op-ai-*` 22 条 → `AiPanelShell.vue` 的 scoped 块，**同时改名 `.aip-*`**（§5.5） |
| CSS **不动** | `.db-*` / `.cc-*` 全部留在 `BankOpDialog.vue` |
| 状态降级为 prop | `aiSqlVisible` / `aiSqlBrowsing` / `aiSqlLoading` / `aiSqlConvId` / `aiConvs` / `aiConvsLoading` / `aiMsgsError` / `aiTurns`→`messages` |
| 逻辑不动 | `aiFillable` / `aiBackfillTip` / `aiMode` / `aiHeadTitle` / `aiHistoryHint` / `aiEmptyHint` / `loadStatusHint` / `openAiSql` / `onGenerateSql` / `onBackfillAiSql` / `lateBindAiConv` 等 |

### 4.2 B（`AiAssistDrawer.vue`）

| 动作 | 内容 |
|---|---|
| 替换 | 根 `el-drawer`（15-20）→ `<ai-panel-shell>` |
| **删除** | header `aa-h` 整块（21-53）：会话下拉 → 壳左列；删除会话按钮 → 壳的「清空对话」位；历史入口 → `#side-actions` |
| 替换 | `.aa-thread`（76-200）→ `#assistant` 插槽内的一条消息 |
| 保留 | 卡片内全部内容**一行不改**：`.aa-fold-head` / `aa-thinking` / 模板与试运行输出 / `aa-notes` / `.aa-apply-row` 三按钮 / `.aa-generating` 进度卡 |
| 搬进 `#composer` | `.aa-foot`（202-302）全部：意图输入 + 补充信息双模 + 银行变量样例 + 动作行 |
| 保留 720px 历史 dialog | 入口挪进 `#side-actions`（筛选/未读是真功能，不能丢） |
| **必须保留的机制** | `consumeAskSlot` 的 `watch(props.visible)`（761-769）、`checkTasksOnOpen()` 顶层裸调（787）、任务表 localStorage（455-589）、`foldAllButLast`（362-367）、`AbortController`、进度轮询 |
| CSS | scoped 501 条按区块去留：header/thread/layout 段随壳走，其余留。全局块删 `.el-drawer.ai-assist-drawer` 那 2 条；`ai-assist-drawer` 类名搬到壳根上让其余 10 条继续命中；删与 scoped 逐字节重复的 16 条（全局 1740-1838） |
| 状态 | `visible` → 壳的 `modelValue`；其余（`intent`/`extraKind`/`sampleVars`/`progress`/`tasks`/`messages`…）留在 B |

### 4.3 归一化的唯一一处

B 的 `messages` 要转成壳的 `ShellMessage`（`{ key, role, userText }`）。转换在 B 侧用一个 computed 做，**壳不认识 B 的 `ThreadMsg`**。同理 A 的 `aiTurns` → `messages`。

---

## 5. 风险与陷阱

### 5.1 scoped 归属：壳搬走后 A 的 `.db-*` 会失效吗？——**不会**

A 的 AI 面板用了 `db-hint` / `db-section-title` / `db-var-list` / `db-var-row` / `db-hint-alert` / `db-sql-actions` / `cc-err-alert`，而它们的 CSS 在 `BankOpDialog.vue` 的 **scoped** 块里。壳搬进独立组件后，**壳自己模板里的元素**不再带 BankOpDialog 的 `data-v` —— 那些规则会对壳失效。

救回来的机制：**插槽内容在父组件的模板里编译，带父组件的 scope id**。所以 A 插槽里的 `.db-section-title` / `.db-var-row`、B 插槽里的 `.aa-*` 全都不受影响。

需要处理的只有**壳自己用到的两处**：`db-hint` → `aip-hint`，`cc-err-alert` → `aip-err`（各加一条壳自己的规则，值与 A 现状一致）。其余外部类名不动。

> 这是本次改造最容易静默炸掉的地方：不报错、只是掉样式。验收必须做**逐项视觉比对**，不能只看 `vue-tsc`。

### 5.2 常驻挂载

`ExampleEditor.vue:509-520` 的挂载**不得加 `v-if`**。壳必须常驻，`v-model` 只控可见性 —— 否则「生成中关掉面板」会丢状态（2026-08-31 用户明确需求）。`el-dialog` 支持常驻挂载 + `v-model` 控显隐。

`consumeAskSlot` 挂在 `watch(() => props.visible)` 上（761-769），日志详情「问 AI」靠它在**打开那一刻**消费 `sessionStorage['simmock:ai-ask']`。改成 dialog 后这条链**必须仍然是 `watch(visible)`**，不能用 `@open` 或 `v-if` 重建 —— 否则槽位静默丢失，表现为「打开 AI 助手输入框是空的」。

### 5.3 测试断言

| 文件 | 影响 |
|---|---|
| `scripts/ai-sql-panel.test.mts`（128 条） | **必须一条不变**。它只测 `utils/aiSqlPanel.ts` 的纯函数；壳复用而不改该文件。这是「共享边界划在壳层」的一个附带收益 —— 换壳不动任何纯函数 |
| `scripts/capture-targets.test.mts`（137 条） | 其中 3 组读 `BankOpDialog.vue` **源码形状**（约 217/265/377 行），钉的是表单侧（`onTestRule` 两分支、`zeroHit`、`op-var-test-hint`、`applyPick`、`max_rows: 1000`、不得出现 `max_rows ?? 100,`）。模板重排后需**逐条核对**再更新，不得顺手删断言 |
| 其余 `.test.mts` | 无 `.vue` 源码读取，不受影响 |

### 5.4 B 侧目前零断言

搜遍 `scripts/*.test.mts`，`AiAssistDrawer` / `ExampleEditor` / `aiVisible` / `ai-btn-notify` **零命中** —— B 侧 UI 形状没有任何测试保护（e2e 层也没有 `data-testid`）。这次改造等于裸奔。

**必须补**：一组针对壳的源码形状断言，钉住
1. 壳里有插槽、且 A/B 的业务内容**不在**壳里（防止后续把业务块又塞回壳）
2. `#footer` 插槽可空（B 不接也要不报错）
3. 壳不引用任何 SQL / template 专属的 api 函数或状态名

### 5.5 类名前缀

`.op-ai-*` 里的 `op` 原本指「operation」，壳被抽成共享组件后这个前缀是**误导**。本次随剪切一并改名为 `aip-*`（AI Panel）。改名是纯查找替换（22 条规则 + 约 15 处模板），无行为风险。

### 5.6 死代码（顺手清，不单独排期）

调研发现 `AiAssistDrawer.vue` 里 5 处有类名无 CSS、或有 CSS 无类名：`.aa-tags`（scoped 1334）、`.aa-explain`（1440）、`.aa-gen-node` 三条（1630-1651，模板用的是 `el-collapse.aa-gen-nodes`）。改造时删除并在 commit message 记一笔。

---

## 6. 验收标准

### 6.1 功能（两处面板都必须逐项过）

- [ ] A：SQL 生成、四态流转（新建/最近/浏览/继续编辑）、⌘Ctrl+Enter、捕获建议「应用」、回填、回填并试运行、`op_id` 迟到补绑、捕获建议合并 —— 行为与改造前逐字一致
- [ ] B：生成模板、思考过程折叠、语法解释、进度三阶段、**停止生成**、三动作（保存并试一试 / 填入并保存 / 仅填入）、720px 并排 diff 确认、日志「问 AI」自动带入、任务跨刷新恢复、未读呼吸提醒、历史三重筛选、补充信息双模、银行变量样例 —— 一项不缺
- [ ] B 常驻挂载：生成中关掉面板再打开，状态与请求仍在
- [ ] B 页脚插槽为空时，壳正常渲染、不报错

### 6.2 视觉

- [ ] A 的面板改造后与改造前**逐项一致**（截图比对）—— 它是基准
- [ ] B 的面板改造后与 A 的**结构一致**：dialog 容器、900px、左历史列 + 右会话流、顶部状态 tag

### 6.3 工程

- [ ] `npm test` 全过；`vue-tsc --noEmit` 零错误
- [ ] `ai-sql-panel.test.mts` 128 条断言**一条未改**
- [ ] 新增壳的源码形状断言（§5.4 三条）
- [ ] `capture-targets.test.mts` 的 3 组形状断言逐条核对后更新，无删除

### 6.4 文档

- [x] `docs/user-manual.md` §7.11 从「抽屉」语义改写为「弹窗 + 左历史列」，同步三动作的位置说明
- [x] `frontend/README.md:40` 目录说明更新

---

## 7. 明确不做

- 不合并两个后端端点
- 不改 `utils/aiSqlPanel.ts` 的导出签名
- 不把 B 的 720px 历史 dialog 并进壳的左列（筛选与未读是真功能，左列放不下）
- 不给 A 补进度轮询 / 可中止（后端 `/ai/sql-assist` 没有进度端点；壳的这些块对 A 是可选的，A 不传就不渲染）
- 不做跨面板的样式统一（`.aa-*` 与 `.db-*` 的字体/间距差异不在本次范围）
