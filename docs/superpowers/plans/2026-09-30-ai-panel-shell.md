# AI 面板共享壳 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development。步骤使用复选框（`- [ ]` 语法）跟踪进度。**每个任务派一个独立 subagent**（上下文隔离，见下方「为什么必须分片」）。

**目标：** 把响应模板的 AI 面板与前后置步骤的 AI 弹窗合并到一份共享壳 `AiPanelShell.vue`，两边能力一项不减。

**架构：** 新建 `components/common/AiPanelShell.vue` 拥有 dialog 容器 + 左历史列 + 右消息流骨架 + 状态 tag + 页脚插槽；每条 AI 消息的内部内容走 `#assistant` 插槽，**插槽内容在父组件模板里编译、带父组件的 scope id**，所以 A 的 `.db-*` 与 B 的 `.aa-*` 一行不动。

**技术栈：** Vue 3 `<script setup>` + TypeScript + Element Plus。前端测试是 Node 直跑 `frontend/scripts/*.mts`（无 jsdom）。

**规格：** `docs/superpowers/specs/2026-09-30-ai-panel-shell-design.md`

---

## 为什么必须分片

本次改造要读的源码量：壳来源 ~130 行模板 + 22 条 CSS，B 侧 1872 行、A 侧 2922 行。**一个会话里全读进来会超出上下文预算**，而且工具输出在每轮末尾权重最高 —— 这正是之前连续中断的直接原因（另一次中断是 187 秒的命令撞上 120 秒超时）。

因此：**一个任务一个 subagent，每个只读它需要的那几个片段。**

---

## 任务 0：壳组件 + 形状断言

**文件**
- 创建：`frontend/src/components/common/AiPanelShell.vue`
- 创建：`frontend/scripts/ai-panel-shell.test.mts`
- 修改：`frontend/package.json`（`test` 脚本里加新测试）

- [ ] **步骤 1：写失败的形状断言**（`scripts/ai-panel-shell.test.mts`）

沿用 `capture-targets.test.mts` 的 `readFileSync` + `has/lacks` 手法。断言三组（对应规格 §5.4）：

```
① 壳拥有骨架，且不认识任何一方的业务：
   has  '.aip-body' / '.aip-side' / '.aip-main' / '.aip-head' / '.aip-stream'
   has  'width="min(900px, 94vw)"' / 'top="6vh"' / 'append-to-body'
   lacks 'sql-assist'  lacks 'template-assist'        ← 不引任何端点
   lacks 'op-ai-'                                     ← 旧前缀已清干净（§5.5）
   lacks 'db-section-title' / 'aa-' / 'db-var-row'    ← 业务块不在壳里
② 三个插槽齐全，footer 可空：
   has '<slot name="assistant"' / 'name="composer"' / 'name="footer"' / 'name="side-actions"'
   has  '#footer' 之外的 footer 渲染带 v-if 或无条件均可（只钉插槽存在）
③ 壳不引 SQL/template 专属状态名：
   lacks 'aiSqlConvId' / 'aiSqlTurns' / 'aiFillable' / 'conversationId' / 'sampleVars'
```

- [ ] **步骤 2：运行验证失败**

`cd frontend && node --experimental-strip-types scripts/ai-panel-shell.test.mts`
预期：FAIL —— `AiPanelShell.vue` 不存在。

- [ ] **步骤 3：从 A 剪切出壳**

1. 从 `BankOpDialog.vue:577-698` 取 `el-dialog` 开标签与 `.op-ai-body`…`#footer` 整段。
2. 壳标记 → `.aip-*`（规格 §3.1）。**user 侧**（`.op-ai-user-text`）保留在壳内；**assistant 侧**的 624-644（A 特有内容）替换成 `<slot name="assistant" :msg="m" :index="i" />`。
3. 壳用到的外部类名换成本壳的：`db-hint` → `aip-hint`、`cc-err-alert` → `aip-err`（规格 §5.1），**其余外部类名不动**。
4. Props / emits 按规格 §3.2 逐个建。`withDefaults(defineProps<...>(), {...})`，`defineEmits<{...}>()`。
5. `ShellMessage` 类型导出（供 A/B 归一化用）。
6. CSS：把 `BankOpDialog.vue` 的 `.op-ai-*` 22 条**剪切**过来，改名 `.aip-*`，加 `.aip-hint` / `.aip-err` 两条。`.db-*` / `.cc-*` 留在 A。
7. 会话标题/时间直接复用 `aiSqlPanel` 的 `convTitle` / `formatConvTime`，**不改 `aiSqlPanel.ts` 一个字**。

- [ ] **步骤 4：验证**

```bash
cd frontend && npm test                      # 断言全过，且既有 128 条 ai-sql-panel 未变
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：两者干净。`npm test` 里 `ai-sql-panel：128 条断言` 数字**必须不变**。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/common/AiPanelShell.vue \
        frontend/scripts/ai-panel-shell.test.mts frontend/package.json
git commit -m "feat(ai): 抽出 AiPanelShell 共享壳（dialog + 左历史列 + 消息流骨架 + 页脚插槽）"
```

---

## 任务 1：A（BankOpDialog）接壳

**文件**
- 修改：`frontend/src/components/workbench/BankOpDialog.vue`（模板 `567-698`、CSS `2549-2690`）
- 测试：`frontend/scripts/ai-panel-shell.test.mts`（加一组）、`frontend/scripts/capture-targets.test.mts`（逐条核对，可能需更新）

- [ ] **步骤 1：加断言（先红）**

```
④ A 已用壳、业务块留在 A 的插槽里：
   has '<ai-panel-shell'
   has  'name="assistant"' / 'name="composer"' / 'name="footer"'
   has  'db-section-title'      ← 仍在 BankOpDialog（插槽内容，scoped 不变）
   has  'db-var-list' / 'db-var-row' / 'applyCaptureSuggestion'
   has  'aiFillable' / 'onBackfillAiSql' / 'onAiIntentKeydown'
   lacks '<div class="op-ai-body"'   ← 壳标记已不在 A 里
   lacks '<aside class="op-ai-side"'
   lacks '.op-ai-stream'             ← A 的 scoped 块里也不再有
```

- [ ] **步骤 2：运行验证失败**

预期 FAIL —— A 还没接壳。

- [ ] **步骤 3：接线**

- 壳标记整段替换为 `<ai-panel-shell v-model="aiSqlVisible" …>` + 三个插槽
- `#assistant`：状态 tag + 错误条 + 「生成的 SQL」「样例数据」「解释」「捕获建议」四块 + 「应用」按钮（**逐字搬，`.db-*` 类名不动**）
- `#composer`：输入 form + 「AI 源」+ 动作行 + ⌘/Ctrl+Enter 提示 + 「清空对话」
- `#footer`：`aiBackfillTip` + 关闭 / 回填 / 回填并试运行
- props 按规格 §4.1「状态降级为 prop」8 项接线；新增一个 computed 把 `aiTurns` 归一化成 `ShellMessage[]`
- 从 A 的 scoped 块删掉已剪走的 `.op-ai-*` 22 条
- **不动的**：`aiSqlPanel.ts` 的任何导出、`.db-*` / `.cc-*` 全部规则、所有 A 的业务函数

- [ ] **步骤 4：逐条核对 `capture-targets.test.mts`**

跑 `npm test`。若红，**逐条**看是哪条、为什么红（多半是模板重排导致字符串位置/上下文变化）。**只许改断言的定位方式，不许删断言、不许放宽判据。** 判据本身（`onTestRule` 两分支各调一次 `ruleTestNote`、`zeroHit:`、`op-var-test-hint`、`applyPick` 的三处、`max_rows: 1000`、不得出现 `max_rows ?? 100,`）必须保持。

- [ ] **步骤 5：验证**

```bash
cd frontend && npm test
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：全过。`ai-sql-panel：128 条断言` 数字不变。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/components/workbench/BankOpDialog.vue \
        frontend/scripts/ai-panel-shell.test.mts frontend/scripts/capture-targets.test.mts
git commit -m "refactor(ai): 前后置步骤的 AI 面板改用共享壳（行为零变化）"
```

---

## 任务 2：B（AiAssistDrawer）接壳

**文件**
- 修改：`frontend/src/components/workbench/AiAssistDrawer.vue`（根 `15-20`、header `21-53`、`76-303`、CSS `1175-1675` + `1677-1872`）
- 测试：`frontend/scripts/ai-panel-shell.test.mts`（加一组）

- [ ] **步骤 1：加断言（先红）**

```
⑤ B 已用壳，12 项能力一条不少：
   has '<ai-panel-shell'
   has  'aa-thinking' / 'aa-notes' / 'aa-apply-row' / 'aa-generating' / 'aa-gen-bar'
   has  'aa-stop'                  ← 可中止
   has  'getGenerationProgress'    ← 进度轮询
   has  'currentAbort'             ← AbortController
   has  'mockapi:ai-tasks' / 'mockapi:ai-unread'   ← 任务跨刷新恢复
   has  'simmock:ai-ask' / 'consumeAskSlot'       ← 日志「问 AI」槽位
   has  'foldAllButLast'
   has  'aa-history-dialog' / 'histUnreadOnly'     ← 720px 历史 dialog 保留
   has  'extraKind' / 'sampleVars'                 ← 补充信息双模 + 银行变量
   lacks '<el-drawer'
   lacks 'aa-h '                                    ← header 整块删除
   lacks 'aa-thread'                                ← 外层交给壳
   lacks '<div class="aa-layout"'
```

- [ ] **步骤 2：运行验证失败**

预期 FAIL。

- [ ] **步骤 3：接线**

1. 根 `el-drawer` → `<ai-panel-shell v-model="visible">`（**不加 `v-if`**，规格 §5.2）
2. header `aa-h` 整块（21-53）删除：会话下拉 → 壳左列；删除会话按钮 → 壳「清空对话」位；历史入口 → `#side-actions`
3. `.aa-thread` → `#assistant` 插槽的一条消息；卡片内全部内容**一行不改**
4. `.aa-foot`（202-302）→ `#composer` 插槽
5. props：`messages` 用一个 computed 把 `ThreadMsg` 归一化成 `ShellMessage[]`；`convs` / `convsLoading` / `activeConvId` / `activeTurnCount` / `mode` / `headTitle` / `emptyHint` / `historyHint` / `loadingHint` / `streamError` / `loading` 各接一个 computed
6. `mode` 用 `panelMode({visible, convId, browsing})` —— **复用，不改**
7. emits：`new-conv` → `newConversation()`；`select-conv` → `onSelectConversation(id)`；`resume-conv` → 退出浏览态
8. CSS：
   - scoped 删掉 header / thread / layout 三段（壳接管）
   - **删 5 处死代码**（规格 §5.6）：`.aa-tags` / `.aa-explain` / `.aa-gen-node` 三条
   - 全局块：删 `.el-drawer.ai-assist-drawer` 那 2 条；删与 scoped 逐字节重复的 16 条（全局 1740-1838）；其余 10 条保留，把 `ai-assist-drawer` 类名搬到壳根上（**壳根 class 由宿主传，或壳内写死 —— 二选一，在 commit message 说明**）

- [ ] **步骤 4：验证**

```bash
cd frontend && npm test
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：全过。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/components/workbench/AiAssistDrawer.vue \
        frontend/scripts/ai-panel-shell.test.mts
git commit -m "refactor(ai): 响应模板的 AI 面板从抽屉改为共享壳（12 项能力保留）"
```

---

## 任务 3：文档同步

**文件**：`docs/user-manual.md`（§7.11）、`frontend/README.md:40`

- [ ] **步骤 1**：用户手册 §7.11 从「抽屉」语义改写为「弹窗 + 左历史列」，同步三动作仍在卡片内的说明
- [ ] **步骤 2**：`README.md:40` 目录说明更新
- [ ] **步骤 3**：Commit

```bash
git commit -m "docs: AI 助手面板改为弹窗形态，同步用户手册与 README"
```

---

## 任务 4：DoD 三关

- [ ] **门槛 1 质疑者审计**：逐项写下结论（发现问题就修 + 补断言）
  - **scoped 归属**（规格 §5.1，最高风险）：A 的 `.db-*`、B 的 `.aa-*` 在插槽内容里仍生效；壳自己的 `.aip-*` 生效；**没有残留的 `op-ai-*`**
  - **常驻挂载**：B 的挂载无 `v-if`；`watch(props.visible)` 链完好（日志「问 AI」不会丢）
  - **存量兼容**：`capture-targets.test.mts` 无断言被删或放宽；`ai-sql-panel.test.mts` 128 条未变
  - **能力不缺**：规格 §6.1 的清单逐项核对
  - **死代码**：§5.6 五处已删
- [ ] **门槛 2 实际验证**

```bash
cd frontend && npm test
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
（本次无后端改动，**不跑 pytest** —— 若中途碰了后端则必须用 MySQL 测试库跑。）

- [ ] **门槛 3 边界用例**（≥5 个，临时脚本放 /tmp，不进仓库）

1. 壳的 `#footer` 为空时正常渲染、不报错
2. B 关闭再打开，生成中状态仍在（常驻挂载）
3. `messages` 为空数组 → 显示空态提示而非空白
4. `loading=true` 时左列与「继续编辑」被锁
5. `streamError` 非空 → 错误条出现；置空 → 消失
6. A 的四态（新建/最近/浏览/继续编辑）逐一走通
7. 日志详情「问 AI」→ 打开面板输入框已带入

- [ ] **门槛 4 视觉**（**必须人工**，subagent 做不了）

在 **5173**（唯一合法端口，AGENTS.md 硬性规则）上对比改造前后：
- A 的面板**逐项一致**（它是基准）
- B 的面板结构与 A 一致：dialog、900px、左历史列 + 右会话流、顶部状态 tag

---

## 自检

**规格覆盖度：** §1 非目标 → 任务 0-2 的「不动的」清单；§3 壳契约 → 任务 0 步骤 3；§4.1 → 任务 1；§4.2 → 任务 2；§4.3 归一化 → 任务 1/2 各一个 computed；§5.1 → 任务 0 步骤 3 第 3 点 + 门槛 1；§5.2 → 任务 2 步骤 3 第 1 点 + 门槛 1；§5.3 → 任务 1 步骤 4；§5.4 → 任务 0 步骤 1 断言组 ①②③；§5.5 → 任务 0 步骤 3；§5.6 → 任务 2 步骤 3 第 8 点；§6 验收 → 门槛 1-4；§7 不做 → 任务 0-2 的范围限定。全部有归属。

**类型一致性：** `ShellMessage` 在任务 0 定义并导出，任务 1/2 引用；`AiPanelMode` 来自 `aiSqlPanel`（不改），任务 0/1/2 一致引用；props 名在规格 §3.2 唯一定义，三处任务不重命名。

**占位符扫描：** 无。任务 2 步骤 3 第 8 点末尾有一个「二选一」的小决策（`ai-assist-drawer` 类名挂在壳根还是宿主传）—— 这不是占位符，是留给实现者的一个选择，且已要求在 commit message 说明。
