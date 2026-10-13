# 前置/后置步骤重设计规格 v2（2026-09-25，审计返工版）

> v1 审计结论“需返工”，本版逐条修复（Critical 1–8、Important 9–17；Minor 18–20 进实现计划备注）。
> 范围不变：DB 查询；API 请求类型操作保持现状；变量环境分组、口令轮换不做。

## 1. 结构与落点（修 Critical-1、Critical-3）

- “不动资产模型”修正为“不动资产语义与引用关系”；以下模型变更为本次必需，随附 DDL 三处同步（模型/migration/`mockapi_schema.sql`，临时库试跑）：
  1. `mockplat_apis` += `pre_steps` JSON NULL、`post_steps` JSON NULL（pre/post 各自 max 10）。
  2. `mockplat_request_logs` += `steps_detail` JSON NULL（一行合记载体，见 §4）。
  3. 新表 `mockplat_datasource_user_grants`（preset_id/project_id/user_id 三元唯一，对标 `mockplat_ai_config_user_grants`）。
  4. `mockplat_bank_variables` += `source` VARCHAR(20) 默认 `手动`（回写时置操作名）。
- `pre_steps` 上移：新逻辑只读 `Api.pre_steps/post_steps`；`ApiExample.pre_steps` 保留一版本做回落（api 列为空才读，记 warning），下版本再删。
- 存量搬迁（migration 数据步，best-effort）：同 api 下各模板 `pre_steps` 按模板 `sort_order`/默认优先合并去重，上限 10，超限截断 + `logger.warning(api_id, 丢弃数)`；空不写。
- 待改调用点清单：`mock.py` pre 解析与渲染链、`bank.py bank_usage` 扫描、`recycle.py` 快照字段、`port.py` 导入导出、`ExampleEditor.vue` 计数与预算、`ai_knowledge.py` 知识条目。

## 2. 变量模型（修 Critical-2、Important-11/12/15）

- 用户承诺不变：UI 手写 `global.x`，裸名进 bank。实现方式：`CaptureRule` 加 `scope: Literal["bank","project"] = "bank"` 字段（`var` 保持裸名正则）；前端提交时拆分 `global.` 前缀→`scope=project`，后端再见 dotted var 直接 422（附文案“用 scope 字段，不要写点”）。
- 执行器写库路径：`execute_pre_steps`/`post` 返回 `(bank, project_writes)`；`project_writes` 由调用方（mock.py 及试运行链路）统一落库 `bank_variables`（`source`=操作名），并发后写覆盖先写（与 bank 合并语义一致，不做锁）。
- 模板命名空间：~~`global.` 仅 UI/文档/占位概念；模板与 usage 正则仍用 `vars.bank.*` / `vars.project.*`~~；**【已废止 2026-10-12】`vars.bank`/`vars.project` 已合并为单一 `vars.global`（硬切换，见用户手册 §7.2）**；`bank_usage` 把 `global.x` 计为 project 引用。附唯一对照表进手册，drawer 占位文案同步改。
- 全局变量页：路由 `projects/:id/workbench/vars`（name `workbench-vars`，新文件 `ProjectVarsView.vue`），导航插在当前项目分组工作台下方、调用日志上方；复用 `bank-variables` CRUD；列表值字段走掩码（新增 `?masked=true` 或 `value_masked` 字段，实现计划二选一；点看调详情明文，需成员权限）。
- 前置区补 fallback 键值编辑器（前后置共用组件，一并补上现缺口）。

## 3. 数据源与授权（修 Critical-7/8、Important-13/14/17）

- 新增个人级授权表（见 §1-3），校验点：建源（preset 实例化）、执行、COUNT 预览、test、联通测试——普通成员须逐级有授权；owner/admin 短路（与 AI 同规则；AI 三元表已存在，本次只补数据源侧）。
- 新增 `POST /api/v1/datasource-presets/{preset_id}/test`（Admin）；授权动作阻塞条件：预设联通测试未通过不得授权（grant 时校验 `last_test_ok` 标记，实现计划定字段落点）。
- 只读范围锁死：跟随行（preset 非空且 follow 真）全字段只读除 `is_enabled`；快照行（preset 非空但 follow 假）可改密码/启用/备注，**禁换绑 `preset_id`**（收紧 update）。
- 口令自锁修复：放行跟随行删除（先自动转快照再删，复用 revoke 转快照逻辑）；重建走正常实例化。跟随行 update 仍只放 `is_enabled`。
- UI 落点：预设管理/授权/联通测试在系统设置→数据源（既有 grant dialog 位）；项目侧数据源区在项目设置（既有），加跟随只读标识 + test 入口 + “写一次”提示；**不给 DataBankDrawer 加第三个 Tab**（它只有操作/变量两 pane）。

## 4. 执行语义、错误码与日志（修 Critical-6、Important-9/10/16）

- post 输入：响应 status/body（截断 4KB）/headers + bank 上下文；post **不允许改写响应 body**，只允许写变量与触发外呼（http 操作），违者 400。
- post http 复用 `execute_operation` 同链路（`_safe_url`、私网拒绝、`follow_redirects=False` 保持）；URL 模板插值在执行前校验（非法 URL 400）。
- 新错误码 `post_steps_failed`：HTTP 500 + 脱敏 body `{error, code, message}`，与 `pre_steps_failed` 同构；前端分支展示 + 跳日志链接。`errors.py` 加码，`mock.py` 脱敏口径照抄 pre。
- 预算：pre/post 各默认 5000ms 独立预算；pre+post+render 合计超 8000ms 保存时警告（可保存；网关实测值由实现计划校准）。
- `steps_detail` 单步 schema：`{op_name, ms, status, error?, captured_vars:[名], sql_trunc(≤500), url}`；脱敏：口令/Key/headers 永不进日志，SQL 超长截断，变量值记掩码。沿用 `request_log` 既有字段，新增列见 §1-2。

## 5. 写入安全（修 Critical-4/5）

- 先实现**活读解析函数**（执行时按 `preset_id` 取预设 host/db —今天 services 层零引用，先补后谈规则）。
- 模型表达：`BankOperation` 加 `is_write` 布尔（migration 默认 false；op 表单加“写入操作”开关，打开才允许非 SELECT）。
- 规则：`is_write` 操作仅允许引用**自建源**；SQL 单语句；执行前二次确认。
- 无 WHERE 或影响多行：同条件 `SELECT COUNT(*)` 预览 + 红色危险框（表名 + 预估行数）。
- COUNT 预览与写执行**同守卫**（项目成员严格版以上；viewer/公开访客不可触发），规格锁死。

## 6. 非目标

- API 请求类型操作语义不变（后置引用时超时/重试/重定向与前置一致，一句话）。
- 变量环境分组、口令轮换、bank 快照调试对照页。
- 操作表“引用”列不做（usage 接口保留）。

## 7. 验收（DoD 三关）

- MySQL 相关单测全过；新 migration 临时库 upgrade/downgrade 试跑；`vue-tsc` 干净。
- 手册同步：前后置章节、全局变量页、授权模型、命名对照表、COUNT/红框说明。
- 回归重点：搬迁前后渲染一致性（抽样模板试运行 diff）、活读切换后旧快照行、异常码前后端对齐、越权矩阵（未授权/viewer/公开项目 × 建源/执行/COUNT/test/授权）。
