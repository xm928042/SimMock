# AI / 数据源授权模型实现计划

- 日期：2026-09-14
- Spec：`docs/superpowers/specs/2026-09-14-ai-datasource-grant-design.md`
- 决策（已确认）：Q1 显式授权 / Q2 默认跟随 / Q3 宽限禁用 / Q4 仅模板+项目侧只读 /
  密码与 Key 写一次、变更走复制（旧秘永不复制）
- 原则：每阶段独立 commit + 复跑验证；存量行为默认不变（存量行快照语义）

## Phase 0：收尾前置（小）

之前中断的顶层菜单拆分只做了一半（子组件 props + 提示样式已进，
父页面拆分未做）。本 Phase 补完，避免后续改同一文件冲突：

- `ProjectSettingsView.vue`：aidata → `AI 配置` / `数据源` 两个顶层 tab
 （`initial-tab` + `hide-nav`），`?tab=aidata` 兼容到 ai
- `ExampleEditor.vue`：`?tab=aidata` → `?tab=ai`
- 验证：`vue-tsc --noEmit -p frontend/tsconfig.json` 通过

## Phase 1：迁移 + 模型（后端）

4 个迁移（一列一版本，照 0027 格式 `if not exists`）：

- `0029_preset_grants.py`（down 0028）：`mockplat_ai_provider_grants` +
  `mockplat_datasource_preset_grants`
  （`id / provider_id|preset_id FK CASCADE / project_id FK CASCADE /
  is_enabled default true / granted_by nullable / created_at`，
  `UK(provider|preset, project)`）
- `0030_ai_follow_preset.py`：`ai_configs.follow_preset bool default false`
  （存量 false，快照语义不变）
- `0031_ds_preset_ref.py`：`data_sources.preset_id FK SET NULL /
  follow_preset bool default false / is_enabled bool default true`
- `0032_project_defaults.py`：`projects.default_ai_binding_id /
  default_datasource_id`（FK SET NULL，nullable）

模型：新建 `backend/app/models/preset_grant.py`（两张表）；
`AIConfig / DataSource / Project` 加列（docstring 同步语义）。

验证：`alembic upgrade head` 全新库 + 存量库各跑一次；
`pytest backend/tests/test_ai_bindings.py` 通过。

## Phase 2：授权接口（后端）

`ai_providers.py`（`datasource_presets.py` 对称 4 个）：

- `GET /ai-providers/{id}/grants`（Admin）→ 已授权项目列表
- `POST /ai-providers/{id}/grants {project_ids[]}`（Admin）→ 批量授权
- `DELETE /ai-providers/{id}/grants/{project_id}`（Admin）→ 取消授权，
  返回 `{affected_follow_rows}` 供前端二次确认
- `PUT /ai-providers/{id}` 加逻辑：禁用时返回 `{affected_projects,
  affected_follow_rows}`；禁用/取消授权记审计（`ai_grant`）
- `GET /projects/{id}/granted-ai-providers`（member）→ 本项目被授预设
  （仅启用且授权启用的；Q1 显式授权落点）
- `POST bindings`：`provider_id` 非空时必须有有效授权，否则 403；
  新建默认 `follow_preset=true`（Q2）
- `GET bindings` 返回加 `origin（system/project）/ system_enabled /
  follow_preset`（`_read_binding` 加字段）

验证：新增 `test_grants.py`（授权 CRUD 权限 403、未授权实例化 403、
取消授权影响计数）；旧测试全过。

## Phase 3：解析链 + 写一次秘密（后端）

`services/ai_assist.py :: resolve_ai_settings`：

- follow 行读预设实时值（地址/模型/协议/超时/代理），Key 用本行
- 跳过：预设禁用 / 授权失效（未授权或 grant 禁用）的行（等同禁用）
- 优先级：调用覆盖 > **项目默认源**（`default_ai_binding_id`，
  失效则回落队列 + warning，不抛错）> 队列 > 系统默认 > env
- 预设删除（`provider_id SET NULL`）→ follow 自动转快照

写一次（AI 与数据源对称）：

- `schemas/bank.py :: DataSourceUpdate`：删 `password` 字段 +
  `extra='forbid'`（带密码 422）；`bank.py :: update_datasource`
  删密码分支
- `ai_assist.py :: AIBindingUpdate`：删 `api_key` + `extra='forbid'`；
  `update_ai_binding` 删 Key 分支
- 复制 = 纯前端（读行非秘密字段 → 预填新建表单 → 密码/Key 必填重填），
  后端无新接口
- `PUT /projects/{id}` 加 `default_ai_binding_id / default_datasource_id`
 （owner 校验沿用现有；目标行必须属于本项目且可用，否则 400）

验证：`test_ai_assist.py` + `test_bank.py` + `test_datasource_types.py`
全过；新增：follow 跟随、禁用跳过、默认源回落、更新带密码/Key 422。

## Phase 4：助手源切换（后端）

- `GET /projects/{id}/ai/sources`（member）：默认位 + 队列启用行 +
  系统默认（可用时）+ env（可用时），各带 `enabled / disabled_reason`
- `TemplateAssistRequest / SqlAssistRequest` 加 `source: {kind:
  default|binding|system|env, binding_id?}`；源不可用 → 回落自动链路 +
  结果带 `warning`（可用性优先，不抛错）
- `ai_status / current-config` 返回加 `binding_id`（抽屉默认选中项目默认位用）
- `sourceLabel` 口径同步（queue/system/override/project_config/env）

验证：新增用例（各 kind 一轮、禁用源回落不抛错）；SQL 助手跨项目仍拒绝。

## Phase 5：前端

API（`api/aiProviders.ts / api/bank.ts`）：grants 增删查、granted 列表、
sources 列表、update 加字段（`follow_preset/is_enabled`）、
create  clones 复用现有 create。

- `SystemSettingsView.vue`：预设表加"授权"列（`已授权 N 个项目`按钮 →
  dialog：项目搜索 + 勾选 + 批量授权/取消）；禁用二次确认显示影响项目数
- `ProjectAiDataTab.vue`：系统级行"系统" tag + 跟随开关；
  系统禁用行置灰 + tooltip；"设为默认"按钮；自建源启用开关；
  "复制"按钮（克隆预填 + 密码/Key 必填）；密码/Key 输入框仅新建/复制时出现，
  编辑态彻底移除（含"留空不改"文案）
- `AiAssistDrawer.vue`：顶部源切换器（默认位/各启用源，禁用置灰），
  抽屉级状态，发送携带 `source`，切会话保留；现有"覆盖"折叠框保留
  （临时代理/温度微调用）
- `DataBankDrawer.vue`：SQL 生成复用同一切换器组件（抽公共组件
  `AiSourceSelect.vue`，两处引用）

验证：`vue-tsc` 通过；手工走查（授权→实例化→跟随→禁用→切换→复制）。

## Phase 6：审计 + DDL + 手册 + 收尾

- 审计 `resource_type` 加 `ai_grant / ds_grant`；变更历史页筛选项同步；
  记录操作人 + 项目 + 预设 + 影响行数
- 旧 `scope=public` 行不动（过渡期兜底）
- **DDL 同步（`mockapi_schema.sql`，每个迁移对应改，不可遗漏）**：
  - 新表：`mockplat_ai_provider_grants` +
    `mockplat_datasource_preset_grants`
    （DROP 区加两行；建表照 alembic 列定义，`is_enabled TINYINT(1)
    DEFAULT 1`，`UK(provider|preset, project)`）
  - 改表：`mockplat_ai_configs` 加 `follow_preset TINYINT(1) DEFAULT 0`；
    `mockplat_data_sources` 加 `preset_id INT NULL / follow_preset
    TINYINT(1) DEFAULT 0 / is_enabled TINYINT(1) DEFAULT 1`；
    `mockplat_projects` 加 `default_ai_binding_id / default_datasource_id INT NULL`
  - DDL 无外键约束惯例延续（只加列/加表，不加 FK）
  - 验证：DDL 整段在空库执行一次 + `alembic upgrade head` 结果 diff
    无遗漏（表/列对齐检查脚本，零 token：`mysqldump --no-data` 对比列名集合）
- **用户手册（`docs/user-manual.md`，随功能同发版，不拖到事后）**：
  - §7.9 数据源节：密码"写一次"规则 + "复制为模板"流程
  - §7.10 AI 助手节：源切换器说明（默认位/系统/项目源、禁用置灰）
  - 新增一节（建议 §15.4 或独立 §20 系统管理）：授权模型——
    系统预设授权、跟随 vs 快照、默认源、系统禁用传播（宽限语义）、
    项目侧只读边界、审计留痕
  - 旧文案同步改："AI 与数据" tab 名（Phase 0 已拆成 AI 配置/数据源）、
    "新密码留空不改"等作废描述
- 全量：`pytest backend/tests/` + `vue-tsc` + `graphify update .`

## 风险与回滚

- 最大风险：`sources` 回落逻辑（Phase 4 测试覆盖，未覆盖不合入）
- `extra='forbid'` 若误伤旧客户端字段 → 先灰度检查前端调用点
  （Phase 5 同步改完再合 Phase 3 前端部分；后端 Phase 3 可先合，
  前端未发版前旧 UI 传密码会 422 —— 故 Phase 3+5 前端部分同一次发布）
- 回滚：各 Phase 独立 commit，按 Phase 逆序 revert；迁移只加列/加表，
  revert 无数据丢失
