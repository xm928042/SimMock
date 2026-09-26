# 前置/后置重设计·前端实现计划（依赖后端计划的“交接”节 API 先落地）

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 接口级前后置编辑区、操作弹窗 global 提示、全局变量页、红色危险确认。

**架构：** 前置编辑从 ExampleEditor 搬到 ApiDetailView（API 级）；ExampleEditor 保留只读提示条；全局变量独立页复用 `bank-variables` API。

**技术栈：** Vue3 + Element Plus 2.7 + TS；`vue-tsc --noEmit` + `audit_deslop.py` 门禁。

## 全局约束（长期有效，每任务执行前重读，违反即打回）

与后端计划同文件头十一约束完全一致（测试+aitest 方法学、DDL 三处同步、手册同步、去 AI 味、风格一致、悬浮/窗口/全屏兼容、兼容矩阵、实证完成、单侧覆盖率≥90%、异常系统化、发散保质量），另加前端两条：
- 交互回归必点：抽屉/弹窗/预算条/红框/导航排序逐项手工走查（dev 环境实测，不只看 tsc）。
- 新增路由与导航命名沿用 `workbench-*` 体系，面包屑与权限门禁（`requiresAuth`）对齐既有路由。

---

## 文件结构

- 修改：`frontend/src/views/ApiDetailView.vue`（新增前后置双区卡片，仿 `ExampleEditor.vue:436-472` 的预算条写法）
- 修改：`frontend/src/components/workbench/ExampleEditor.vue`（前置区改只读提示条，链到 API 级编辑）
- 修改：`frontend/src/components/workbench/DataBankDrawer.vue`（捕获占位加 global 提示、fallback 键值编辑器、提交拆 `global.` 前缀）
- 创建：`frontend/src/views/ProjectVarsView.vue`（全局变量页，仿 `DataBankDrawer.vue:99-116` 变量表列）
- 修改：`frontend/src/router.ts`（`workbench` children 加 `{ path: 'vars', name: 'workbench-vars', component: () => import('@/views/ProjectVarsView.vue') }`，照抄 73-77 行格式）
- 修改：`frontend/src/components/AppShell.vue`（当前项目分组，工作台下方、调用日志上方加全局变量入口，照抄 76-92 行 tooltip+router-link 结构，图标用 `Coin`）
- 修改：`frontend/src/api/bank.ts`（masked 参数、COUNT 调用、scope 提交）
- 文档：`docs/user-manual.md`（UI 章节截图级文字：入口位置、字段说明）

---

### 任务 1：ApiDetailView 前后置双区 + ExampleEditor 只读化

**文件：**
- 修改：`frontend/src/views/ApiDetailView.vue`、`frontend/src/components/workbench/ExampleEditor.vue:436-472`

- [ ] **步骤 1：ApiDetailView 加双区**（放在基本信息卡之后、响应模板列表之前）：前置区/后置区各含：操作下拉（`bankOps` 复用 ExampleEditor 的拉取逻辑）+ required 开关 + fallback 键值输入（`变量=值` 每行一个，提交转 `Record`）+ 删除 + 添加按钮；前置区复用预算条（`Σtimeout/5000` + `el-progress`，照抄 ExampleEditor.vue:445-454）；后置区独立预算条（同式，文案“独立预算”）。保存走既有“保存接口”通道透传 `pre_steps/post_steps`。
- [ ] **步骤 2：ExampleEditor 前置区改只读条**：456-472 行替换为提示条“前置步骤已上移到接口级，点此去接口编辑”（链到当前 api），保留计数显示；删除本地增删逻辑。
- [ ] **步骤 3：验证**：`./node_modules/.bin/vue-tsc --noEmit` 干净；`python3 .opencode/skills/deslop/scripts/audit_deslop.py frontend/src/views/ApiDetailView.vue` 零命中。
- [ ] **步骤 4：Commit**。

### 任务 2：操作弹窗（global 提示 + 前缀拆分 + fallback 编辑器已在任务 1）

**文件：**
- 修改：`frontend/src/components/workbench/DataBankDrawer.vue`（188-196 捕获行、204-213 求值区）

- [ ] **步骤 1：捕获行提示与提交拆分**：var 输入框 placeholder 改为“变量名：裸名进 bank，global. 写回项目（如 global.token）”；提交时 `v.startsWith('global.')` → `{var: 去前缀, scope: 'project'}`，否则 `{var, scope: 'bank'}`；回显时反向拼回（`scope==='project'` 显示 `global.`+名）。
- [ ] **步骤 2：验证**：`vue-tsc` 干净；audit 零命中；手动点一遍新建操作弹窗（空样例求值提示仍在）。
- [ ] **步骤 3：Commit**。

### 任务 3：全局变量页 + 导航 + 路由

**文件：**
- 创建：`frontend/src/views/ProjectVarsView.vue`
- 修改：`frontend/src/router.ts`、`frontend/src/components/AppShell.vue`、`frontend/src/api/bank.ts`

- [ ] **步骤 1：新建页面**（仿 DataBankDrawer 变量表列：变量名/值/来源/更新时间/操作）：值列默认调 `masked=true` 显示掩码值，“查看”调明文（成员权限，后端 403 则 toast）；新建/编辑/删除弹窗照抄 `DataBankDrawer.vue:238-246` 三字段（变量名 required/值/备注）+ 来源列只读显示（`source` 字段）。
- [ ] **步骤 2：路由与导航**：router children 加 vars 路由（照抄格式）；AppShell 当前项目分组在工作台下方、调用日志上方加入口（照抄 tooltip+router-link，图标 `Coin`，需在图标 import 行加 `Coin`）。
- [ ] **步骤 3：验证**：`vue-tsc` 干净；audit 零命中；进页面走一遍增删改查（mockapi_test 数据）。
- [ ] **步骤 4：Commit**。

### 任务 4：写入红框确认 + 收尾手册

**文件：**
- 修改：`frontend/src/components/workbench/DataBankDrawer.vue`（试运行/执行区）、`docs/user-manual.md`

- [ ] **步骤 1：红框流程**：写操作（`is_write`）点执行 → 先调 COUNT 端点 → 无 WHERE 或 count>1 弹 `ElMessageBox.confirm`（`type: 'error'`，文案含表名+预估行数，由 COUNT 入参/ op 表单带出；表名取 SQL 首个 FROM，可用简单正则 `/from\s+(\w+)/i`，取不到显示“未知表”不断行）→ 确认才执行。
- [ ] **步骤 2：后置失败体展示**：先 grep 前端 `pre_steps_failed` 引用位置，`post_steps_failed` 在同一位置同形态展示（加跳日志链接）。
- [ ] **步骤 2：手册同步**：前后置章节、全局变量页入口与字段、授权模型、命名对照表（global./vars.project/vars.bank）、COUNT/红框说明。
- [ ] **步骤 3：验证**：`vue-tsc` + audit 全干净；回归点一遍数据银行抽屉（操作表删引用列；变量 Tab 引用列保留）。
- [ ] **步骤 4：Commit**。
