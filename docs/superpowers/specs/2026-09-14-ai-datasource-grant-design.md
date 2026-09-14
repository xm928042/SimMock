# AI / 数据源授权模型设计（系统 → 项目）

- 日期：2026-09-14
- 状态：待评审（§8 四个待确认点，若无异议按 ★ 推荐实现）
- 背景：用户提出系统管理员配置系统级 AI / 数据源后授权给项目；
  授权后项目侧可见并标记"系统级"；项目可配自己的源、设默认源、可禁用；
  系统级禁用向下传播且项目不可改；AI 助手中可切换源。

## 0. 目标与非目标

目标：授权可见 + 引用跟随 + 默认源 + 禁用传播 + 助手切换，闭环。

- 系统预设可授权给指定项目；项目侧统一视图（系统级打标 + 自建并存）
- 项目可设默认源、可禁用自建源；系统禁用向下传播（项目侧置灰不可改）
- AI 助手（模板生成 + SQL 生成）源切换器：默认落项目默认位，可切系统/项目源，禁用源不可选

非目标：跨项目共享（A 项目的源给 B 项目用）、配额/计费、Key 轮换、
系统级存 Key、硬中断进行中的生成。

## 1. 现状盘点

| 资产 | 系统级 | 项目级 | 关系 |
|---|---|---|---|
| AI | `mockplat_ai_providers`（无 Key 纯模板；读放行登录用户，写仅管理员） | `mockplat_ai_configs` scope=project（`provider_id` 引用但**创建即复制值**，改预设不影响已建行；`priority`/`is_enabled` 队列语义；Key 加密独存） | 伪引用（快照） |
| 数据源 | `mockplat_datasource_presets`（无密码纯模板；同权限口径） | `mockplat_data_sources`（自建；`password_enc`；**无启用开关、无预设引用列、无默认标记**） | 无关联（填表） |

解析链（`resolve_ai_settings`）：调用覆盖 `override(binding_id)` >
项目队列（priority，坏 Key 顺延）> 旧链路兼容 > 系统默认
（`ai_default_provider_id` + env Key）> 环境变量。

差距：G1 无授权关系（任何项目可基于任何预设实例化）；
G2 引用是快照非跟随；G3 项目无"默认源"概念（靠 priority 最小冒充）；
G4 数据源无禁用开关；G5 助手只能覆盖项目队列行，切不到系统/env；
G6 系统禁用无传播语义。

## 2. 授权模型

### 2.1 授权关系表（新增两张，AI / 数据源对称）

`mockplat_ai_provider_grants`：`id / provider_id FK CASCADE /
project_id FK CASCADE / is_enabled（暂停该项目授权，不断关系）/
granted_by / created_at`，`UK(provider_id, project_id)`。

`mockplat_datasource_preset_grants`：同构（`preset_id` 替换 `provider_id`）。

取消授权 ≠ 禁用预设：取消 = 收回资格（引用行失效）；禁用 = 全站失效（§2.4）。

### 2.2 项目侧引用行（活引用 + 快照并存）

AI 队列行加列 `follow_preset bool default false`：

- `true` = 活引用：地址/模型/协议/超时/代理**跟随预设当前值**，
  Key 仍用本行独存；`false` = 实例化快照（现状行为，原样保留）。
- 解析时 follow 行读预设实时值；预设禁用 / 授权失效 → 该行**跳过**
  （等同禁用），前端标"系统已禁用"、开关置灰。
- 预设删除 → `provider_id SET NULL`（现状），follow 自动转快照
  （已复制值保留， continuity 不断）。

数据源行加列 `preset_id FK SET NULL / follow_preset bool /
is_enabled bool default true`（对称；`is_enabled` 补 G4 缺口）。

**密码写一次 + 复制为模板（2026-09-14 已确认）**：

- 数据源 `password` 一旦写入，不可查看、不可原位修改：
  更新接口忽略/拒绝密码字段（留空≠不改，而是根本不接受）。
- 需变更密码（轮换/换账号）→ 用"复制为模板"功能：克隆该行全部
  连接参数为新行（`follow_preset=false` 独立快照），密码字段留空、
  必须重新填写，**旧密码永不复制**。
- follow 行（`follow_preset=true`）全字段只读：连接参数跟随预设、
  密码不可改；想改任何一项同样走"复制为模板"脱离跟随。
- AI 行 `api_key` 同规则（2026-09-14 已确认）：Key 写一次、更新接口
  拒绝 api_key 字段；轮换走 AI 行的"复制"功能（新行 Key 必填重填、
  旧 Key 永不复制）。

默认源：`mockplat_projects` 加 `default_ai_binding_id /
default_datasource_id`（FK SET NULL，仅 owner 可改）。

### 2.3 生效优先级（新）

调用覆盖（助手切换器选定）> **项目默认源** > 项目队列（priority，
跳过系统禁用/授权失效行）> 系统默认 > 环境变量。

默认源失效（被删/被系统禁用）→ 自动回落队列 + 前端 toast 提示，
不抛错（助手可用性优先）。

### 2.4 系统禁用传播（宽限语义）

- 预设 `is_enabled=false`：所有 follow 引用行解析跳过；项目侧开关置灰
  不可改；助手切换器置灰不可选；**已实例化快照行不受影响**
  （已断开关联，符合预期）。
- 宽限：只影响**新解析**（新会话/新发送）；进行中生成因 `AISettings`
  已快照天然不受影响，零成本。
- 管理员禁用 / 取消授权需二次确认（对话框显示影响项目数）+ 记审计（§5）。

### 2.5 数据源授权只含模板（不含密码）

预设本来就不存密码，授权天然只含连接模板（host/port/库名/用户）；
项目实例化时填**自己的只读账号**。SQL 助手只能选本项目数据源
（含授权实例化来的），跨项目引用拒绝（已有测试保护，不动）。

## 3. 接口设计（全部在现有路由文件上加字段/加端点，不新建文件）

系统侧（写 AdminDep，读 UserDep 不变）：

- `GET /ai-providers/{id}/grants` → 已授权项目列表
- `POST /ai-providers/{id}/grants {project_ids[]}` → 批量授权
- `DELETE /ai-providers/{id}/grants/{project_id}` → 取消授权
  （返回影响：该项目 follow 行数，前端二次确认用）
- `PUT /ai-providers/{id}`（已有，加逻辑）→ 禁用时返回影响项目数
- 数据源预设同构 4 个（`datasource_presets.py`）

项目侧（`require_member`，默认源仅 owner）：

- `GET ai-bindings` 返回加 `origin（system/project）/ system_enabled /
  follow_preset`（`_read_binding` 加字段，无新接口）
- `PUT bindings/{bid}` 加 `follow_preset / is_enabled`（现有接口加字段）
- `PUT /projects/{id}` 加 `default_ai_binding_id /
  default_datasource_id`（`updateProject` 加字段）
- 数据源 CRUD 加 `is_enabled / preset_id / follow_preset`（`bank.py` 加字段）

助手侧：

- `GET /projects/{id}/ai/sources` → 可选源列表
  （默认位 + 项目队列启用行 + 系统默认（若可用）+ env（若可用），
  各带 `enabled / disabled_reason`）
- `POST template-assist / sql-assist` 加 `source: {kind:
  default|binding|system|env, binding_id?}`；源不存在/被禁用 →
  回落自动链路 + 结果带 `warning`，不抛错。

## 4. 前端

- 系统设置页：预设表加"授权"列（"已授权 N 个项目"按钮 → 授权管理
  dialog：项目搜索 + 勾选 + 批量授权/取消）；禁用按钮二次确认显示影响项目数。
- 项目 AI 配置 / 数据源页：系统级行打"系统" tag + "跟随预设更新"开关；
  系统禁用行置灰 + tooltip 说明；"设为默认"按钮；自建源禁用开关。
- AI 助手抽屉：顶部源切换器（select）：默认（项目默认位）/ 各启用源；
  禁用源置灰不可选；抽屉级状态，每次发送携带，切换会话保留。
- DataBankDrawer SQL 生成：复用同一源切换器组件。

## 5. 审计

新增 `resource_type`：`ai_grant`（授权/取消/系统禁用传播）、
`ds_grant`；变更历史页筛选项同步加两项。记录操作人 + 项目 + 预设 +
影响行数。旧 `scope=public` 行不动（过渡期兜底保留）。

## 6. 迁移（expand-contract，一列一版本）

- 0029：grants 两张表；0030：`ai_configs.follow_preset`；
  0031：`data_sources.preset_id/follow_preset/is_enabled`；
  0032：`projects.default_ai_binding_id/default_datasource_id`。
- 存量 `provider_id` 非空行 `follow_preset=false`（保持快照语义，
  管理员可逐一切跟随，不静默改变行为）。

## 7. 测试（后端 pytest，前端 vue-tsc + 手工）

- 授权 CRUD 权限：非管理员写 403；未授权项目不可见（若 Q1 选显式授权）。
- 系统禁用传播：follow 行解析跳过、快照行不受影响、`sources` 置灰。
- 默认源回落：默认源被删/禁用 → 回落队列 + warning。
- `source` 参数：binding/system/env 各一轮；禁用源请求 → 回落不抛错。
- 数据源：跨项目引用仍拒绝（既有测试）；授权实例化密码自填加密落库。
- `vue-tsc --noEmit` 通过。

## 8. 决策记录（2026-09-14 已全部确认，按此实现）

- Q1 授权可见性：**显式授权**——管理员逐项目授权，默认无资格。
  未授权项目不可见该预设、不可实例化。
- Q2 新建引用默认值：**默认跟随**（活引用，`follow_preset=true`）；
  用户可手动切为快照。存量行保持快照（§6），管理员可逐一切跟随。
- Q3 系统禁用强度：**宽限语义**——仅新解析受影响（新会话/新发送），
  进行中生成因 `AISettings` 已快照天然不受影响；禁用/取消授权需二次
  确认（显示影响项目数）+ 审计留痕。
- Q4 数据源密码：**已确认——仅模板授权（项目自填只读账号），
  且项目管理员不可修改系统级信息**：预设内容、启用状态、授权关系对项目侧
  均为只读；系统禁用的引用行开关置灰不可操作；AI 助手切换器中禁用源置灰
  不可选。项目管理员仅可管理自己实例化行的 Key/密码、跟随开关（§2.2）、
  默认源与自建源启停。

## 9. 设计判断（回复"你觉得呢"）

- 方向成立：授权 + 标记 + 默认 + 禁用传播 + 助手切换，闭环完整，
  且 AI / 数据源对称，一套 grants 机制前后端复用。
- 系统禁用必须用宽限语义：硬中断下管理员一次手滑全站 AI 断；
  而进行中生成因 settings 已快照天然不受影响，宽限是零成本正确。
- 数据源只授模板：内网库密码跨项目共享风险高，且现状 preset
  本来就不存密码，模板授权是顺水推舟。
- 风险提示：`sources` 回落逻辑是可用性关键，实现时必须配测试（§7 第 4 条），
  否则"切到一个坏源整个助手变砖"。
